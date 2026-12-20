"""File de tâches (SQS). Le message ne contient que des identifiants, jamais de contenu."""
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol
from uuid import UUID

from .config import settings

log = logging.getLogger("docguard.jobs")


@dataclass
class Message:
    receipt_handle: str
    body: str
    receive_count: int


class JobQueue(Protocol):
    enabled: bool

    def enqueue_extraction(self, tenant_id: UUID, document_id: UUID) -> None: ...
    def enqueue_analysis(self, tenant_id: UUID, document_id: UUID) -> None: ...
    def receive(self, max_messages: int, wait_seconds: int) -> list[Message]: ...
    def delete(self, msg: Message) -> None: ...
    def retry_later(self, msg: Message, delay_seconds: int) -> None: ...


class NullQueue:
    """File désactivée (étape 1) : le document reste 'uploaded'."""
    enabled = False

    def enqueue_extraction(self, tenant_id, document_id) -> None:
        raise RuntimeError("queue disabled")

    def enqueue_analysis(self, tenant_id, document_id) -> None:
        raise RuntimeError("queue disabled")

    def receive(self, max_messages, wait_seconds):
        return []

    def delete(self, msg) -> None: ...
    def retry_later(self, msg, delay_seconds) -> None: ...


class SqsQueue:
    enabled = True

    def __init__(self, queue_url: str, region: str, endpoint_url: str | None):
        import boto3
        from botocore.config import Config

        self.url = queue_url
        self.client = boto3.client(
            "sqs", region_name=region, endpoint_url=endpoint_url,
            config=Config(retries={"max_attempts": 5, "mode": "standard"}),
        )

    def _send(self, kind: str, tenant_id: UUID, document_id: UUID) -> None:
        body = json.dumps({"v": 1, "type": kind, "tenant_id": str(tenant_id), "document_id": str(document_id)})
        self.client.send_message(QueueUrl=self.url, MessageBody=body)

    def enqueue_extraction(self, tenant_id: UUID, document_id: UUID) -> None:
        self._send("extract", tenant_id, document_id)

    def enqueue_analysis(self, tenant_id: UUID, document_id: UUID) -> None:
        self._send("analyze", tenant_id, document_id)

    def receive(self, max_messages: int = 5, wait_seconds: int = 20) -> list[Message]:
        resp = self.client.receive_message(
            QueueUrl=self.url, MaxNumberOfMessages=max(1, min(max_messages, 10)),
            WaitTimeSeconds=wait_seconds, AttributeNames=["ApproximateReceiveCount"],
        )
        return [Message(m["ReceiptHandle"], m["Body"],
                        int(m.get("Attributes", {}).get("ApproximateReceiveCount", "1")))
                for m in resp.get("Messages", [])]

    def delete(self, msg: Message) -> None:
        self.client.delete_message(QueueUrl=self.url, ReceiptHandle=msg.receipt_handle)

    def retry_later(self, msg: Message, delay_seconds: int) -> None:
        # Le message redevient visible après ce délai (backoff exponentiel côté worker)
        self.client.change_message_visibility(
            QueueUrl=self.url, ReceiptHandle=msg.receipt_handle, VisibilityTimeout=delay_seconds)


@lru_cache
def _build(backend: str, url: str | None, region: str, endpoint: str | None) -> JobQueue:
    if backend == "sqs":
        assert url
        return SqsQueue(url, region, endpoint)
    return NullQueue()


def get_queue() -> JobQueue:
    s = settings
    return _build(s.queue_backend, s.sqs_queue_url, s.aws_region, s.aws_endpoint_url)
