import json
import os
import subprocess
import tempfile
import time
import traceback
import uuid
from pathlib import Path
from urllib.parse import unquote_plus

import boto3
import psycopg
from boto3.exceptions import RetriesExceededError, S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image, ImageOps

from .core import bucket, db, derived, queue, region, sqs, store

Image.MAX_IMAGE_PIXELS = 16000000


def run(*args):
    return subprocess.check_output(args, timeout=90)


def process(row):
    ident = str(row["id"])
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / "input"
        jpg = Path(folder) / "thumb.jpg"
        mp4 = Path(folder) / "clip.mp4"
        store.download_file(
            bucket, "raw/" + ident, str(src), ExtraArgs={"VersionId": row["version"]}
        )
        files = [(jpg, "image/jpeg")]
        if row["kind"] == "photos":
            with Image.open(src, formats=["JPEG", "PNG", "WEBP"]) as img:
                if img.width * img.height > 16000000:
                    raise ValueError("Too many pixels")
                img.thumbnail((1440, 1440))
                ImageOps.exif_transpose(img).convert("RGB").save(jpg, quality=87)
        else:
            opts = ["-v", "error", "-protocol_whitelist", "file", "-f", "mov"]
            info = json.loads(
                run(
                    "ffprobe",
                    *opts,
                    "-show_streams",
                    "-show_format",
                    "-of",
                    "json",
                    src,
                )
            )
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            if (
                not 0 < float(info["format"]["duration"]) <= 30
                or video["width"] * video["height"] > 2304000
            ):
                raise ValueError("Reel exceeds limits")
            run(
                "ffmpeg",
                *opts,
                "-threads",
                "1",
                "-i",
                src,
                "-t",
                "30",
                "-vf",
                "scale=720:720:force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-threads",
                "1",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                mp4,
            )
            run("ffmpeg", "-v", "error", "-i", mp4, "-frames:v", "1", jpg)
            files.append((mp4, "video/mp4"))
        for file, mime in files:
            store.upload_file(
                str(file),
                derived,
                "published/" + ident + file.suffix,
                ExtraArgs={"ContentType": mime},
            )


table = boto3.resource("dynamodb", region_name=region).Table(os.environ["UPLOAD_TABLE"])


def events(msg):
    if msg.get("Event") == "s3:TestEvent":
        return
    if "retry" in msg:
        yield str(uuid.UUID(msg["retry"])), msg["version"]
        return
    for rec in msg["Records"]:
        obj = rec["s3"]["object"]
        path = unquote_plus(obj["key"])
        if (
            rec["s3"]["bucket"]["name"] != bucket
            or not path.startswith("raw/")
            or not rec["eventName"].startswith("ObjectCreated:")
        ):
            raise ValueError("Unexpected S3 event")
        version = obj["versionId"]
        if not version or version == "null":
            raise ValueError("Missing version")
        yield str(uuid.UUID(path[4:])), version


def handle(ident, version):
    with db() as c:
        row = c.execute(
            "SELECT * FROM items WHERE id=%s FOR UPDATE", (ident,)
        ).fetchone()
        if (
            not row
            or row["state"] in ("ready", "deleted")
            or row["version"] not in (None, version)
        ):
            return
        if row["state"] == "failed":
            raise ValueError("Awaiting explicit retry or redrive")
        if row["kind"] not in ("photos", "reels"):
            raise ValueError("Invalid media type")
        row["version"] = version
        c.execute(
            "UPDATE items SET state='queued',version=%s WHERE id=%s", (version, ident)
        )
    key = {"upload_id": ident}
    owner = str(uuid.uuid4())
    now = int(time.time())
    try:
        table.update_item(
            Key=key,
            UpdateExpression="SET holder=:o, lease_end=:t, source_version=:v, phase=:p",
            ConditionExpression="attribute_not_exists(upload_id) OR (source_version=:v AND lease_end < :n AND phase <> :done)",
            ExpressionAttributeValues={
                ":o": owner,
                ":t": now + 360,
                ":n": now,
                ":v": version,
                ":p": "WORKING",
                ":done": "READY",
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        prior = table.get_item(Key=key, ConsistentRead=True).get("Item", {})
        if prior.get("phase") != "READY" or prior.get("source_version") != version:
            raise ValueError("Lease busy") from exc
    else:
        try:
            process(row)
        except (
            OSError,
            ValueError,
            KeyError,
            StopIteration,
            subprocess.SubprocessError,
            Image.DecompressionBombError,
            RetriesExceededError,
            S3UploadFailedError,
            BotoCoreError,
            ClientError,
        ):
            table.update_item(
                Key=key,
                ConditionExpression="holder=:o",
                UpdateExpression="SET lease_end=:zero, phase=:p",
                ExpressionAttributeValues={":o": owner, ":zero": 0, ":p": "ERROR"},
            )
            with db() as c:
                c.execute(
                    "UPDATE items SET attempts=attempts+1,state=CASE WHEN attempts>=2 THEN 'failed' ELSE 'queued' END WHERE id=%s AND state='queued'",
                    (ident,),
                )
            raise
        table.update_item(
            Key=key,
            ConditionExpression="holder=:o AND lease_end>=:n",
            UpdateExpression="SET phase=:p",
            ExpressionAttributeValues={
                ":o": owner,
                ":n": int(time.time()),
                ":p": "READY",
            },
        )
    with db() as c:
        if c.execute(
            "UPDATE items SET state='ready' WHERE id=%s AND version=%s AND state='queued'",
            (ident, version),
        ).rowcount:
            c.execute("UPDATE revision SET rev=rev+1")


def consume(msg):
    for ident, version in events(json.loads(msg["Body"])):
        handle(ident, version)
    sqs.delete_message(QueueUrl=queue, ReceiptHandle=msg["ReceiptHandle"])


if __name__ == "__main__":
    while True:
        try:
            batch = sqs.receive_message(
                QueueUrl=queue,
                MaxNumberOfMessages=1,
                WaitTimeSeconds=20,
                VisibilityTimeout=390,
            )
            for msg in batch.get("Messages", []):
                consume(msg)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            StopIteration,
            subprocess.SubprocessError,
            Image.DecompressionBombError,
            BotoCoreError,
            ClientError,
            psycopg.Error,
            RetriesExceededError,
            S3UploadFailedError,
        ):
            traceback.print_exc()
            time.sleep(3)
