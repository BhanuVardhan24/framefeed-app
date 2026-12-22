import os
import uuid

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def application():
    if os.getenv("GITHUB_ACTIONS") != "true":
        pytest.skip("Run using isolated GitHub Actions services")

    os.environ.update(
        AWS_REGION="ap-south-1",
        AWS_EC2_METADATA_DISABLED="true",
        AWS_ACCESS_KEY_ID="testing",
        AWS_SECRET_ACCESS_KEY="testing",
        DATABASE_URL=("postgresql://postgres:ephemeral-ci@localhost/postgres"),
        REDIS_URL="redis://localhost:6379/0",
        RAW_BUCKET="ci-raw",
        DERIVED_BUCKET="ci-output",
        QUEUE_URL="unused",
        UPLOAD_TABLE="ci-uploads",
    )

    os.environ.setdefault(
        "SESSION_KEY",
        uuid.uuid4().hex,
    )

    from app import init, main
    from app.migrations.v2_expand import main as expand

    assert init

    expand()
    expand()

    return main


def test_auth_required(application, monkeypatch):
    monkeypatch.setattr(application, "role", "web")

    client = TestClient(application.api)

    response = client.get("/v2/feed/all")

    assert response.status_code == 401


def test_cursor_pagination(application, monkeypatch):
    from app.core import db

    monkeypatch.setattr(application, "role", "web")

    client = TestClient(
        application.api,
        headers={"X-Framefeed": "1"},
    )

    username = uuid.uuid4().hex[:12]

    credentials = {
        "name": username,
        "pw": uuid.uuid4().hex,
    }

    registration = client.post(
        "/auth/register",
        json=credentials,
    )

    assert registration.status_code == 200

    expected = set()

    with db() as conn:
        for number in range(8):
            ident = str(uuid.uuid4())

            expected.add(ident)

            conn.execute(
                """
                INSERT INTO items (
                    id,
                    author,
                    kind,
                    body,
                    state
                )
                VALUES (
                    %s,
                    %s,
                    'posts',
                    %s,
                    'ready'
                )
                """,
                (
                    ident,
                    username,
                    f"Pagination test {number}",
                ),
            )

        conn.execute("UPDATE revision SET rev = rev + 1 WHERE id = 1")

    collected = []
    cursor = ""
    page_sizes = []

    for _ in range(4):
        response = client.get(
            "/v2/feed/all",
            params={
                "author": username,
                "cursor": cursor,
            },
        )

        assert response.status_code == 200

        result = response.json()

        assert result["version"] == "v2"

        page_sizes.append(len(result["items"]))

        collected.extend(row["id"] for row in result["items"])

        cursor = result["next_cursor"]

        if not cursor:
            break

    assert page_sizes == [3, 3, 2]
    assert len(collected) == 8
    assert len(set(collected)) == 8
    assert set(collected) == expected

    original = client.get(
        "/feed/all",
        params={"author": username},
    )

    assert original.status_code == 200
    assert len(original.json()["items"]) == 8

    invalid = client.get(
        "/v2/feed/all",
        params={"cursor": "invalid-cursor"},
    )

    assert invalid.status_code == 400

    first = client.get(
        "/v2/feed/all",
        params={"author": username},
    ).json()

    wrong_author = client.get(
        "/v2/feed/all",
        params={
            "author": "different",
            "cursor": first["next_cursor"],
        },
    )

    assert wrong_author.status_code == 400
