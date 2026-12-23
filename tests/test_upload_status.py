from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException


def test_upload_status_requires_authentication(
    monkeypatch,
    v3_module,
):
    request = SimpleNamespace(session={})

    with pytest.raises(HTTPException) as exc:
        v3_module.upload_status(request)

    assert exc.value.status_code == 401


@pytest.fixture
def v3_module(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv(
        "AWS_EC2_METADATA_DISABLED",
        "true",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY",
        "testing",
    )
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://postgres:ephemeral-ci@localhost/postgres",
    )
    monkeypatch.setenv(
        "REDIS_URL",
        "redis://localhost:6379/0",
    )
    monkeypatch.setenv("RAW_BUCKET", "ci-raw")
    monkeypatch.setenv("DERIVED_BUCKET", "ci-output")
    monkeypatch.setenv("QUEUE_URL", "unused")
    monkeypatch.setenv("UPLOAD_TABLE", "ci-uploads")

    from app import upload_status

    return upload_status


def test_processing_and_retry_states(
    monkeypatch,
    v3_module,
):
    database = MagicMock()

    connection = database.return_value.__enter__.return_value

    connection.execute.return_value.fetchall.return_value = [
        {
            "id": "first",
            "kind": "photos",
            "state": "queued",
            "attempts": 0,
            "elapsed_seconds": 10,
            "created": "2026-12-23",
        },
        {
            "id": "second",
            "kind": "reels",
            "state": "queued",
            "attempts": 1,
            "elapsed_seconds": 45,
            "created": "2026-12-23",
        },
        {
            "id": "third",
            "kind": "photos",
            "state": "failed",
            "attempts": 3,
            "elapsed_seconds": 100,
            "created": "2026-12-23",
        },
    ]

    monkeypatch.setattr(
        v3_module,
        "db",
        database,
    )

    request = SimpleNamespace(session={"user": "bhanu"})

    result = v3_module.upload_status(request)

    assert result["version"] == "v3"

    assert result["processing"] == 2
    assert result["failed"] == 1

    first, second, third = result["uploads"]

    assert first["delayed"] is False
    assert first["can_retry"] is False

    assert second["delayed"] is True
    assert second["can_retry"] is False

    assert third["can_retry"] is True

    query, parameters = connection.execute.call_args.args

    assert "author = %s" in query
    assert parameters == ("bhanu",)
