import json
import os
import uuid
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def modules():
    if os.getenv("GITHUB_ACTIONS") != "true":
        pytest.skip("Run against isolated GitHub Actions services")
    os.environ.update(
        AWS_REGION="ap-south-1",
        AWS_EC2_METADATA_DISABLED="true",
        AWS_ACCESS_KEY_ID="testing",
        AWS_SECRET_ACCESS_KEY="testing",
        DATABASE_URL="postgresql://postgres:ephemeral-ci@localhost/postgres",
        REDIS_URL="redis://localhost:6379/0",
        SESSION_KEY=uuid.uuid4().hex,
        RAW_BUCKET="ci-raw",
        DERIVED_BUCKET="ci-output",
        QUEUE_URL="unused",
        UPLOAD_TABLE="ci-uploads",
    )
    from app import init, main, worker

    assert init
    return main, worker


def test_auth_and_post(modules, monkeypatch):
    m, _ = modules
    monkeypatch.setattr(m, "role", "posts")
    a = TestClient(m.api, headers={"X-Framefeed": "1"})
    b = TestClient(m.api, headers={"X-Framefeed": "1"})
    assert a.get("/feed/posts").status_code == 401
    for client in (a, b):
        creds = {"name": uuid.uuid4().hex[:10], "pw": uuid.uuid4().hex}
        assert client.post("/auth/register", json=creds).status_code == 200
        assert client.post("/auth/logout", json={}).status_code == 200
        assert client.post("/auth/login", json=creds).status_code == 200
    path = "/content/posts/"
    data = a.post(path + "create", json={"body": "AWS lab"}).json()
    assert b.post(path + "delete", json=data).status_code == 403
    assert b.post(path + "like", json=data).status_code == 200
    assert a.post(path + "comment", json={**data, "body": "Working"}).status_code == 200
    assert a.get("/feed/posts").json()["items"][0]["likes"] == 1
    assert a.get("/feed/posts").json()["cache"] == "hit"
    assert a.post(path + "delete", json=data).status_code == 200
    assert not a.get("/feed/posts").json()["items"]


def test_duplicate_delivery(modules, monkeypatch):
    m, w = modules
    ident = str(uuid.uuid4())
    with m.db() as c:
        c.execute(
            "INSERT INTO items(id,kind,body,state) VALUES (%s,'photos','','waiting')",
            (ident,),
        )
    for key in ["sqs", "table", "process"]:
        monkeypatch.setattr(w, key, Mock())
    rec = {
        "eventName": "ObjectCreated:Post",
        "s3": {
            "bucket": {"name": "ci-raw"},
            "object": {"key": "raw/" + ident, "versionId": "v1"},
        },
    }
    msg = {"Body": json.dumps({"Records": [rec]}), "ReceiptHandle": "sample"}
    w.consume(msg)
    w.consume(msg)
    assert w.process.call_count == 1
    assert w.sqs.delete_message.call_count == 2
    with m.db() as c:
        assert (
            c.execute("SELECT state FROM items WHERE id=%s", (ident,)).fetchone()[
                "state"
            ]
            == "ready"
        )
    rec["s3"]["bucket"]["name"] = "wrong"
    with pytest.raises(ValueError):
        w.consume({**msg, "Body": json.dumps({"Records": [rec]})})
    assert w.sqs.delete_message.call_count == 2
