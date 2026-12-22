import os

import psycopg


def main() -> None:
    print("Starting FrameFeed V2 schema expansion")

    with psycopg.connect(
        os.environ["DATABASE_URL"],
        autocommit=True,
        connect_timeout=15,
    ) as conn:
        conn.execute("SET lock_timeout = '5s'")
        conn.execute("SET statement_timeout = '120s'")

        columns = conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'items'
            """
        ).fetchall()

        existing = {row[0] for row in columns}

        required = {
            "id",
            "created",
            "state",
            "kind",
            "author",
        }

        missing = required - existing

        if missing:
            raise RuntimeError(f"Required columns missing: {sorted(missing)}")

        print("Existing V1 schema verified")

        conn.execute(
            """
            CREATE INDEX CONCURRENTLY IF NOT EXISTS
                items_ready_cursor_v2
            ON public.items (created DESC, id DESC)
            WHERE state = 'ready'
            """
        )

        result = conn.execute(
            """
            SELECT
                i.indisvalid,
                i.indisready,
                pg_get_indexdef(i.indexrelid)
            FROM pg_index i
            WHERE i.indexrelid =
                to_regclass('public.items_ready_cursor_v2')
              AND i.indrelid = 'public.items'::regclass
            """
        ).fetchone()

        if not result or not result[0] or not result[1]:
            raise RuntimeError("V2 cursor index is missing or invalid")

        definition = result[2]

        if (
            "(created DESC, id DESC)" not in definition
            or "state" not in definition
            or "'ready'" not in definition
        ):
            raise RuntimeError("Unexpected cursor index definition")

        print("Index definition verified")
        print(definition)

        count = conn.execute(
            """
            SELECT count(*)
            FROM public.items
            WHERE state = 'ready'
            """
        ).fetchone()

        print(f"Existing ready posts: {count[0]}")
        print("FrameFeed V2 expansion completed")


if __name__ == "__main__":
    main()
