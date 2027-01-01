"""AWS connections, made once and reused. Permissions come from the Lambda's role, so there are no keys here."""
from functools import lru_cache


@lru_cache
def client(service: str):
    import boto3  # not needed on your own computer
    from botocore.config import Config
    return boto3.client(service, config=Config(connect_timeout=3, read_timeout=10, retries={"total_max_attempts": 3}))
