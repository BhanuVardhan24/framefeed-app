import hashlib
import json
import os
from datetime import datetime
from uuid import UUID

import redis
from fastapi import HTTPException, Request
from itsdangerous import BadData, URLSafeTimedSerializer

from .core import cache, db, link

PAGE_SIZE = 3
CURSOR_TTL = 3600
CACHE_TTL = 60

serializer = URLSafeTimedSerializer(
    os.environ["SESSION_KEY"],
    salt="framefeed-v2-timeline-cursor",
)


def encode_cursor(row: dict, author: str, user: str) -> str:
    return serializer.dumps(
        {
            "created": row["created"],
            "id": row["id"],
            "author": author,
            "user": user,
        }
    )


def decode_cursor(
    token: str,
    author: str,
    user: str,
) -> tuple[datetime, UUID]:
    try:
        payload = serializer.loads(
            token,
            max_age=CURSOR_TTL,
        )

        if not isinstance(payload, dict):
            raise TypeError("Invalid payload")

        if payload.get("author") != author or payload.get("user") != user:
            raise ValueError("Cursor context mismatch")

        created = datetime.fromisoformat(payload["created"])

        if created.tzinfo is None:
            raise ValueError("Timezone required")

        return created, UUID(payload["id"])

    except (
        BadData,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid or expired cursor",
        ) from exc


def read_rows(
    conn,
    author: str,
    position: tuple[datetime, UUID] | None,
) -> list[dict]:
    if position is None:
        created = None
        ident = None
    else:
        created, ident = position

    rows = conn.execute(
        """
        SELECT
            i.id::text AS id,
            i.author,
            i.kind,
            i.body,
            i.created::text AS created,

            (
                SELECT count(*)
                FROM likes
                WHERE item = i.id
            ) AS likes,

            (
                SELECT json_agg(
                    json_build_object(
                        'name', username,
                        'body', body
                    )
                    ORDER BY id
                )
                FROM comments
                WHERE item = i.id
            ) AS comments

        FROM items i

        WHERE i.state = 'ready'

          AND (
              %s = ''
              OR i.author = %s
          )

          AND (
              %s::timestamptz IS NULL
              OR (i.created, i.id)
                 < (%s::timestamptz, %s::uuid)
          )

        ORDER BY i.created DESC, i.id DESC

        LIMIT %s
        """,
        (
            author,
            author,
            created,
            created,
            ident,
            PAGE_SIZE + 1,
        ),
    ).fetchall()

    return rows


def add_media_links(rows: list[dict]) -> None:
    for row in rows:
        if row["kind"] == "posts":
            continue

        base = "published/" + row["id"]

        suffix = ".jpg" if row["kind"] == "photos" else ".mp4"

        path = base + suffix

        row.update(
            url=link(path),
            download=link(path, True),
            thumb=link(base + ".jpg"),
        )


def paginated_timeline(
    request: Request,
    author: str = "",
    cursor: str = "",
) -> dict:
    user = request.session.get("user")

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Sign in",
        )

    if len(author) > 24 or len(cursor) > 2048:
        raise HTTPException(
            status_code=400,
            detail="Invalid pagination parameters",
        )

    position = decode_cursor(cursor, author, user) if cursor else None

    with db() as conn:
        revision = conn.execute("SELECT rev FROM revision WHERE id = 1").fetchone()[
            "rev"
        ]

        position_key = (
            f"{position[0].isoformat()}:{position[1]}" if position else "first"
        )

        identity = json.dumps(
            [author, position_key, PAGE_SIZE],
            separators=(",", ":"),
        )

        fingerprint = hashlib.sha256(identity.encode()).hexdigest()

        key = f"timeline:v2:{revision}:all:{fingerprint}"

        try:
            raw = cache.get(key)
        except redis.RedisError:
            raw = None

        if raw:
            rows = json.loads(raw)
        else:
            rows = read_rows(conn, author, position)

            try:
                cache.setex(
                    key,
                    CACHE_TTL,
                    json.dumps(rows),
                )
            except redis.RedisError:
                pass

        pending = conn.execute(
            """
            SELECT id::text, kind, state
            FROM items
            WHERE author = %s
              AND state IN ('queued', 'failed')
            ORDER BY created DESC
            LIMIT 10
            """,
            (user,),
        ).fetchall()

    has_more = len(rows) > PAGE_SIZE

    rows = rows[:PAGE_SIZE]

    next_cursor = encode_cursor(rows[-1], author, user) if rows and has_more else None

    add_media_links(rows)

    return {
        "user": user,
        "items": rows,
        "pending": pending,
        "cache": "hit" if raw else "miss",
        "next_cursor": next_cursor,
        "has_more": has_more,
        "page_size": PAGE_SIZE,
        "version": "v2",
    }
