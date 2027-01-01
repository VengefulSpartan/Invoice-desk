"""Uploaded files: an S3 bucket on AWS, a folder on your own computer."""
from uuid import uuid4

from . import config, seed
from .aws import client


def save(workspace_id, content: bytes, mime: str) -> str:
    """The name is random, and never uses the file name the visitor chose."""
    key = f"uploads/{workspace_id}/{uuid4()}"
    if config.UPLOADS_BUCKET:
        client("s3").put_object(Bucket=config.UPLOADS_BUCKET, Key=key, Body=content, ContentType=mime)
    else:
        path = config.LOCAL_UPLOADS / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return key


def file_of(row: dict) -> tuple[bytes, str]:
    """The document behind an invoice row, and its type."""
    if row["sample"]:
        return seed.sample_file(row["sample"])
    if config.UPLOADS_BUCKET:
        return client("s3").get_object(Bucket=config.UPLOADS_BUCKET, Key=row["file_key"])["Body"].read(), row["mime"]
    return (config.LOCAL_UPLOADS / row["file_key"]).read_bytes(), row["mime"]
