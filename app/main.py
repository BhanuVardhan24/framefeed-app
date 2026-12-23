import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import psycopg
import redis
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from botocore.exceptions import ClientError
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.middleware.sessions import SessionMiddleware

from .core import browser, bucket, cache, db, link, queue, sqs, store
from .metrics import CACHE_REQUESTS, HTTPMetricsMiddleware, start_metrics
from .pagination import paginated_timeline
from .regression import check_timeline_regression
from .upload_status import upload_status

role = os.getenv("ROLE", "web")
kinds = ("photos", "reels", "posts")


@asynccontextmanager
async def lifespan(app):
    start_metrics()
    yield


api = FastAPI(
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

api.add_middleware(HTTPMetricsMiddleware)

api.add_middleware(
    SessionMiddleware,
    secret_key=os.environ["SESSION_KEY"],
    same_site="strict",
    max_age=43200,
)

ph = PasswordHasher()


def require(condition, msg="Access denied", code=403):
    if not condition:
        raise HTTPException(code, msg)


@api.get("/v2/feed/all")
def feed_v2(
    request: Request,
    author: str = "",
    cursor: str = "",
):
    if role != "web":
        raise HTTPException(
            status_code=404,
            detail="Not found",
        )

    return paginated_timeline(
        request=request,
        author=author,
        cursor=cursor,
    )


@api.get("/release")
def release():
    return {
        "application": "framefeed",
        "version": "v4",
        "role": role,
        "feature": "timeline-release-candidate",
    }


@api.get("/v3/uploads/status")
def media_upload_status(request: Request):
    if role != "web":
        raise HTTPException(
            status_code=404,
            detail="Not found",
        )

    return upload_status(request)


@api.get("/health")
def health():
    return {"role": role}


@api.get("/ready")
def ready():
    with db() as c:
        c.execute("SELECT rev FROM revision")

    return health()


@api.get("/")
def index():
    folder = Path(__file__).parent

    html = (folder / "index.html").read_text(encoding="utf-8")
    css = (folder / "upload-status.css").read_text(encoding="utf-8")
    javascript = (folder / "upload-status.js").read_text(encoding="utf-8")

    html = html.replace(
        "<!-- V3_UPLOAD_CSS -->",
        f"<style>{css}</style>",
    )

    html = html.replace(
        "<!-- V3_UPLOAD_JS -->",
        f"<script>{javascript}</script>",
    )

    return HTMLResponse(
        content=html,
        headers={"Cache-Control": "no-store"},
    )


@api.get("/assets/upload-status.css")
def upload_status_css():
    return FileResponse(
        Path(__file__).with_name("upload-status.css"),
        media_type="text/css",
    )


@api.get("/assets/upload-status.js")
def upload_status_js():
    return FileResponse(
        Path(__file__).with_name("upload-status.js"),
        media_type="application/javascript",
    )


@api.post("/auth/{action}")
def auth(action: str, r: Request, data: dict):
    require(r.headers.get("x-framefeed") == "1")

    r.session.clear()

    if action == "logout":
        return {}

    name = str(data.get("name", "")).lower().strip()
    pw = str(data.get("pw", ""))

    require(
        re.fullmatch("[a-z0-9_]{3,24}", name) and 8 <= len(pw) <= 128,
        "Use 3–24 username letters, digits or underscores and 8–128 password characters",
        400,
    )

    with db() as c:
        if action == "register":
            try:
                c.execute(
                    "INSERT INTO users VALUES (%s,%s)",
                    (name, ph.hash(pw)),
                )
            except psycopg.errors.UniqueViolation:
                raise HTTPException(409, "Username taken")

        else:
            user = c.execute(
                "SELECT pw FROM users WHERE name=%s",
                (name,),
            ).fetchone()

            try:
                require(
                    user and ph.verify(user["pw"], pw),
                    "Invalid login",
                    401,
                )
            except VerifyMismatchError:
                raise HTTPException(401, "Invalid login")

    r.session["user"] = name

    return {"user": name}


@api.get("/feed/{kind}")
def feed(kind: str, r: Request, author: str = ""):
    user = r.session.get("user")

    require(user, "Sign in", 401)

    require(kind in (*kinds, "all") and len(author) <= 24)

    check_timeline_regression(
        request=r,
        kind=kind,
        role=role,
    )

    if role == "web" and kind != "all":
        return forward(
            kind,
            r,
            "/feed/" + kind,
            params={"author": author},
        )

    require(kind == role or (role == "web" and kind == "all"))

    with db() as c:
        rev = c.execute("SELECT rev FROM revision").fetchone()["rev"]

        key = f"timeline:{rev}:{kind}:{author}"

        try:
            raw = cache.get(key)

            if raw:
                CACHE_REQUESTS.labels("hit").inc()
            else:
                CACHE_REQUESTS.labels("miss").inc()

        except redis.RedisError:
            CACHE_REQUESTS.labels("error").inc()
            raw = None

        if raw:
            rows = json.loads(raw)

        else:
            rows = c.execute(
                """
                SELECT id::text,author,kind,body,created::text,
                (SELECT count(*) FROM likes WHERE item=i.id) AS likes,
                (SELECT json_agg(json_build_object('name',username,'body',body) ORDER BY id) FROM comments WHERE item=i.id) AS comments
                FROM items i WHERE state='ready' AND (%s='all' OR kind=%s)
                AND (%s='' OR author=%s) ORDER BY created DESC,id DESC LIMIT 50
                """,
                (kind, kind, author, author),
            ).fetchall()

            try:
                cache.setex(
                    key,
                    60,
                    json.dumps(rows),
                )
            except redis.RedisError:
                pass

        pending = c.execute(
            """
            SELECT id::text,kind,state
            FROM items
            WHERE author=%s
            AND state IN ('queued','failed')
            ORDER BY created DESC
            LIMIT 10
            """,
            (user,),
        ).fetchall()

    for row in rows:
        if row["kind"] != "posts":
            base = "published/" + row["id"]

            path = base + (".jpg" if row["kind"] == "photos" else ".mp4")

            row.update(
                url=link(path),
                download=link(path, True),
                thumb=link(base + ".jpg"),
            )

    return {
        "user": user,
        "items": rows,
        "pending": pending,
        "cache": "hit" if raw else "miss",
    }


def forward(kind, r, path, **kwargs):
    try:
        res = httpx.request(
            r.method,
            "http://" + kind + ":8000" + path,
            headers={
                "cookie": r.headers.get("cookie", ""),
                "x-framefeed": "1",
            },
            timeout=10,
            **kwargs,
        )

        return Response(
            res.content,
            status_code=res.status_code,
            media_type="application/json",
        )

    except httpx.HTTPError:
        raise HTTPException(
            503,
            kind + " service unavailable",
        )


@api.post("/content/{kind}/{action}")
def change(kind: str, action: str, r: Request, data: dict):
    user = r.session.get("user")

    require(user and r.headers.get("x-framefeed") == "1" and kind in kinds)

    require(
        action
        in (
            "create",
            "finish",
            "like",
            "comment",
            "delete",
            "retry",
        )
    )

    if role == "web":
        return forward(
            kind,
            r,
            f"/content/{kind}/{action}",
            json=data,
        )

    require(role == kind)

    body = str(data.get("body", "")).strip()

    require(
        len(body) <= 1500,
        "Text too long",
        400,
    )

    with db() as c:
        if action == "create":
            ident = str(uuid.uuid4())

            require(
                kind != "posts" or body,
                "Write something first",
                400,
            )

            c.execute(
                """
                INSERT INTO items(id,author,kind,body,state)
                VALUES (%s,%s,%s,%s,%s)
                """,
                (
                    ident,
                    user,
                    kind,
                    body,
                    "ready" if kind == "posts" else "waiting",
                ),
            )

            if kind != "posts":
                size = (8 if kind == "photos" else 24) * 1024**2

                intent = browser.generate_presigned_post(
                    bucket,
                    "raw/" + ident,
                    Conditions=[["content-length-range", 1, size]],
                    ExpiresIn=300,
                )

                return {
                    "id": ident,
                    "intent": intent,
                }

        else:
            ident = str(data.get("id", ""))

            require(re.fullmatch("[a-f0-9-]{36}", ident))

            row = c.execute(
                """
                SELECT *
                FROM items
                WHERE id=%s AND kind=%s
                FOR UPDATE
                """,
                (ident, kind),
            ).fetchone()

            require(
                row and row["state"] != "deleted",
                "Post unavailable",
                404,
            )

            if action in ("finish", "delete", "retry"):
                require(row["author"] == user)

                if action == "delete":
                    c.execute(
                        "UPDATE items SET state='deleted' WHERE id=%s",
                        (ident,),
                    )

                elif action == "retry":
                    require(row["state"] == "failed")

                    sqs.send_message(
                        QueueUrl=queue,
                        MessageBody=json.dumps(
                            {
                                "retry": ident,
                                "version": row["version"],
                            }
                        ),
                    )

                    c.execute(
                        """
                        UPDATE items
                        SET state='queued',attempts=0
                        WHERE id=%s
                        """,
                        (ident,),
                    )

                elif row["state"] == "waiting":
                    try:
                        meta = store.head_object(
                            Bucket=bucket,
                            Key="raw/" + ident,
                        )

                    except ClientError:
                        raise HTTPException(
                            409,
                            "Upload missing",
                        )

                    require(
                        meta.get("VersionId") not in (None, "null"),
                        "Enable S3 versioning",
                        503,
                    )

                    c.execute(
                        """
                        UPDATE items
                        SET state='queued',version=%s
                        WHERE id=%s
                        """,
                        (meta["VersionId"], ident),
                    )

            else:
                require(row["state"] == "ready")

                if action == "like":
                    if not c.execute(
                        """
                        DELETE FROM likes
                        WHERE item=%s AND username=%s
                        """,
                        (ident, user),
                    ).rowcount:
                        c.execute(
                            "INSERT INTO likes VALUES (%s,%s)",
                            (ident, user),
                        )

                else:
                    require(
                        body,
                        "Empty comment",
                        400,
                    )

                    c.execute(
                        """
                        INSERT INTO comments(item,username,body)
                        VALUES (%s,%s,%s)
                        """,
                        (ident, user, body),
                    )

        c.execute("UPDATE revision SET rev=rev+1")

        return {"id": ident}
