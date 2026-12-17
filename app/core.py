import os

import boto3
import psycopg
import redis
from botocore.config import Config
from psycopg.rows import dict_row

region = os.environ["AWS_REGION"]
bucket = os.environ["RAW_BUCKET"]
derived = os.environ["DERIVED_BUCKET"]
queue = os.environ["QUEUE_URL"]
store = boto3.client(
    "s3",
    region_name=region,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)
browser = store
sqs = boto3.client("sqs", region_name=region)
cache = redis.Redis.from_url(
    os.environ["REDIS_URL"], socket_connect_timeout=1, socket_timeout=1
)


def db():
    return psycopg.connect(
        os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=5
    )


def link(key, download=False):
    params = {"Bucket": derived, "Key": key}
    if download:
        params["ResponseContentDisposition"] = "attachment"
    return store.generate_presigned_url("get_object", Params=params, ExpiresIn=600)
