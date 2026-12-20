"""Faux S3 + SQS en mémoire (moto) : les tests n'ont besoin ni d'AWS ni de LocalStack."""
import os

import boto3
import pytest
from moto import mock_aws

from app import jobs, storage
from app.config import settings

REGION = "ca-central-1"
BUCKET = "docguard-test"


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
                 "AWS_DEFAULT_REGION": REGION}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        sqs = boto3.client("sqs", region_name=REGION)
        url = sqs.create_queue(QueueName="docguard-extract")["QueueUrl"]

        monkeypatch.setattr(settings, "storage_backend", "s3")
        monkeypatch.setattr(settings, "queue_backend", "sqs")
        monkeypatch.setattr(settings, "s3_bucket", BUCKET)
        monkeypatch.setattr(settings, "sqs_queue_url", url)
        monkeypatch.setattr(settings, "aws_region", REGION)
        monkeypatch.setattr(settings, "aws_endpoint_url", None)
        storage._build.cache_clear()
        jobs._build.cache_clear()
        yield type("Aws", (), {"s3": s3, "sqs": sqs, "queue_url": url, "bucket": BUCKET})
        storage._build.cache_clear()
        jobs._build.cache_clear()
