from fastapi import HTTPException, Request

from .core import db

DELAY_SECONDS = 30


def upload_status(request: Request) -> dict:
    user = request.session.get("user")

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Sign in",
        )

    with db() as conn:
        rows = conn.execute(
            """
            SELECT
                id::text AS id,
                kind,
                state,
                attempts,
                created::text AS created,

                GREATEST(
                    0,
                    EXTRACT(
                        EPOCH FROM (NOW() - created)
                    )::bigint
                ) AS elapsed_seconds

            FROM items

            WHERE author = %s

              AND kind IN ('photos', 'reels')

              AND state IN ('queued', 'failed')

            ORDER BY created DESC, id DESC

            LIMIT 20
            """,
            (user,),
        ).fetchall()

    uploads = []

    for row in rows:
        elapsed = int(row["elapsed_seconds"])

        state = row["state"]

        delayed = state == "queued" and elapsed >= DELAY_SECONDS

        uploads.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "state": state,
                "attempts": row["attempts"],
                "elapsed_seconds": elapsed,
                "delayed": delayed,
                "can_retry": state == "failed",
                "created": row["created"],
            }
        )

    return {
        "version": "v3",
        "uploads": uploads,
        "processing": sum(item["state"] == "queued" for item in uploads),
        "failed": sum(item["state"] == "failed" for item in uploads),
    }
