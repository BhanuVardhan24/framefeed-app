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
from boto3.exceptions import (
    RetriesExceededError,
    S3UploadFailedError,
)
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
)
from PIL import Image, ImageOps

from .core import (
    bucket,
    db,
    derived,
    queue,
    region,
    sqs,
    store,
)
from .metrics import observe_media, start_metrics

# ==========================================================
# Worker configuration
# ==========================================================

Image.MAX_IMAGE_PIXELS = 16000000

table = boto3.resource(
    "dynamodb",
    region_name=region,
).Table(os.environ["UPLOAD_TABLE"])


# ==========================================================
# Execute media processing commands
# ==========================================================


def run(*args):
    return subprocess.check_output(
        args,
        timeout=90,
    )


# ==========================================================
# Download and process uploaded media
# ==========================================================


def process(row):
    ident = str(row["id"])

    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / "input"
        jpg = Path(folder) / "thumb.jpg"
        mp4 = Path(folder) / "clip.mp4"

        # Download the specific S3 object version.
        store.download_file(
            bucket,
            "raw/" + ident,
            str(src),
            ExtraArgs={
                "VersionId": row["version"],
            },
        )

        files = [
            (jpg, "image/jpeg"),
        ]

        # --------------------------------------------------
        # Photo processing
        # --------------------------------------------------

        if row["kind"] == "photos":
            with Image.open(
                src,
                formats=["JPEG", "PNG", "WEBP"],
            ) as img:
                if img.width * img.height > 16000000:
                    raise ValueError("Too many pixels")

                img.thumbnail((1440, 1440))

                ImageOps.exif_transpose(img).convert("RGB").save(
                    jpg,
                    quality=87,
                )

        # --------------------------------------------------
        # Reel processing
        # --------------------------------------------------

        else:
            opts = [
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov",
            ]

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

            video = next(
                stream for stream in info["streams"] if stream["codec_type"] == "video"
            )

            duration = float(info["format"]["duration"])

            pixels = video["width"] * video["height"]

            if not 0 < duration <= 30 or pixels > 2304000:
                raise ValueError("Reel exceeds limits")

            # Convert uploaded video into a processed MP4.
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
                "scale=720:720:"
                "force_original_aspect_ratio=decrease:"
                "force_divisible_by=2",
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

            # Generate a thumbnail for the reel.
            run(
                "ffmpeg",
                "-v",
                "error",
                "-i",
                mp4,
                "-frames:v",
                "1",
                jpg,
            )

            files.append((mp4, "video/mp4"))

        # --------------------------------------------------
        # Upload processed media to the derived S3 bucket
        # --------------------------------------------------

        for file, mime in files:
            store.upload_file(
                str(file),
                derived,
                "published/" + ident + file.suffix,
                ExtraArgs={
                    "ContentType": mime,
                },
            )


# ==========================================================
# Parse S3 and retry events received through SQS
# ==========================================================


def events(msg):
    # Ignore the S3 notification configuration test event.
    if msg.get("Event") == "s3:TestEvent":
        return

    # Handle explicit application retry requests.
    if "retry" in msg:
        yield str(uuid.UUID(msg["retry"])), msg["version"]

        return

    # Handle regular S3 upload events.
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


# ==========================================================
# Claim processing ownership and publish media
# ==========================================================


def handle(ident, version):
    # ------------------------------------------------------
    # Validate the upload against PostgreSQL
    # ------------------------------------------------------

    with db() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM items
            WHERE id = %s
            FOR UPDATE
            """,
            (ident,),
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

        connection.execute(
            """
            UPDATE items
            SET state = 'queued',
                version = %s
            WHERE id = %s
            """,
            (version, ident),
        )

    # ------------------------------------------------------
    # DynamoDB distributed processing ownership
    # ------------------------------------------------------

    key = {
        "upload_id": ident,
    }

    owner = str(uuid.uuid4())

    now = int(time.time())

    try:
        table.update_item(
            Key=key,
            UpdateExpression=(
                "SET holder=:o, lease_end=:t, source_version=:v, phase=:p"
            ),
            ConditionExpression=(
                "attribute_not_exists(upload_id) "
                "OR (source_version=:v "
                "AND lease_end < :n "
                "AND phase <> :done)"
            ),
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

        prior = table.get_item(
            Key=key,
            ConsistentRead=True,
        ).get("Item", {})

        if prior.get("phase") != "READY" or prior.get("source_version") != version:
            raise ValueError("Lease busy") from exc

    else:
        # --------------------------------------------------
        # Prometheus-instrumented media processing
        # --------------------------------------------------

        try:
            with observe_media():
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
            # Release the processing lease after failure.
            table.update_item(
                Key=key,
                ConditionExpression="holder=:o",
                UpdateExpression=("SET lease_end=:zero, phase=:p"),
                ExpressionAttributeValues={
                    ":o": owner,
                    ":zero": 0,
                    ":p": "ERROR",
                },
            )

            # Record the failed processing attempt.
            with db() as connection:
                connection.execute(
                    """
                    UPDATE items
                    SET attempts = attempts + 1,
                        state = CASE
                            WHEN attempts >= 2
                            THEN 'failed'
                            ELSE 'queued'
                        END
                    WHERE id = %s
                      AND state = 'queued'
                    """,
                    (ident,),
                )

            raise

        # --------------------------------------------------
        # Mark processing complete in DynamoDB
        # --------------------------------------------------

        table.update_item(
            Key=key,
            ConditionExpression=("holder=:o AND lease_end>=:n"),
            UpdateExpression="SET phase=:p",
            ExpressionAttributeValues={
                ":o": owner,
                ":n": int(time.time()),
                ":p": "READY",
            },
        )

    # ------------------------------------------------------
    # Publish the timeline entry in PostgreSQL
    # ------------------------------------------------------

    with db() as connection:
        updated = connection.execute(
            """
            UPDATE items
            SET state = 'ready'
            WHERE id = %s
              AND version = %s
              AND state = 'queued'
            """,
            (ident, version),
        ).rowcount

        if updated:
            connection.execute(
                """
                UPDATE revision
                SET rev = rev + 1
                """
            )


# ==========================================================
# Process and acknowledge SQS messages
# ==========================================================


def consume(msg):
    for ident, version in events(json.loads(msg["Body"])):
        handle(ident, version)

    # Acknowledge only after successful processing.
    sqs.delete_message(
        QueueUrl=queue,
        ReceiptHandle=msg["ReceiptHandle"],
    )


# ==========================================================
# Worker entry point
# ==========================================================

if __name__ == "__main__":
    # Start the Prometheus metrics HTTP server on port 9102.
    start_metrics()

    print(
        "FrameFeed media worker started",
        flush=True,
    )

    print(
        "Prometheus metrics available on port 9102",
        flush=True,
    )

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
