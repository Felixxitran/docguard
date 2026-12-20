"""Stockage des fichiers : disque local (dev/tests) ou S3 chiffré (production).

Les routes et le worker n'utilisent que l'interface `Storage` : passer de
local à S3 est un changement de configuration, pas de code.
"""
import re
import shutil
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Protocol

from .config import settings

# Clé valide = "<uuid tenant>/<uuid document>.pdf" et RIEN d'autre.
# Bloque ../ et toute clé qui sortirait du dossier d'un client.
_KEY_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
                     r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.pdf$")


class StorageError(Exception):
    pass


class ObjectTooLarge(StorageError):
    pass


def check_key(key: str) -> str:
    if not _KEY_RE.match(key):
        raise StorageError("invalid storage key")
    return key


class Storage(Protocol):
    def put(self, key: str, fileobj: BinaryIO) -> None: ...
    def get_bytes(self, key: str, max_bytes: int) -> bytes: ...
    def delete(self, key: str) -> None: ...
    def presigned_get_url(self, key: str, filename: str, expires: int) -> str | None: ...


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / check_key(key)).resolve()
        if self.root not in path.parents:  # ceinture et bretelles
            raise StorageError("invalid storage key")
        return path

    def put(self, key: str, fileobj: BinaryIO) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fileobj.seek(0)
        with open(path, "wb") as out:
            shutil.copyfileobj(fileobj, out)

    def get_bytes(self, key: str, max_bytes: int) -> bytes:
        path = self._path(key)
        if path.stat().st_size > max_bytes:
            raise ObjectTooLarge(key)
        return path.read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def presigned_get_url(self, key: str, filename: str, expires: int) -> str | None:
        return None  # pas d'URL signée sur disque local


class S3Storage:
    def __init__(self, bucket: str, region: str, endpoint_url: str | None, kms_key_id: str | None):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.kms_key_id = kms_key_id
        self.client = boto3.client(
            "s3", region_name=region, endpoint_url=endpoint_url,
            config=Config(signature_version="s3v4", retries={"max_attempts": 5, "mode": "standard"},
                          s3={"addressing_style": "path" if endpoint_url else "auto"}),
        )

    def _encryption_args(self) -> dict:
        # Chiffrement au repos exigé à chaque écriture (SSE-KMS si une clé est fournie)
        if self.kms_key_id:
            return {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id}
        return {"ServerSideEncryption": "AES256"}

    def put(self, key: str, fileobj: BinaryIO) -> None:
        check_key(key)
        fileobj.seek(0)
        self.client.upload_fileobj(
            fileobj, self.bucket, key,
            ExtraArgs={"ContentType": "application/pdf", **self._encryption_args()},
        )

    def get_bytes(self, key: str, max_bytes: int) -> bytes:
        check_key(key)
        obj = self.client.get_object(Bucket=self.bucket, Key=key)
        if obj["ContentLength"] > max_bytes:
            raise ObjectTooLarge(key)
        return obj["Body"].read()

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=check_key(key))

    def presigned_get_url(self, key: str, filename: str, expires: int) -> str | None:
        safe = re.sub(r'[^A-Za-z0-9._-]', "_", filename)[:100] or "document.pdf"
        return self.client.generate_presigned_url(
            "get_object", ExpiresIn=expires,
            Params={"Bucket": self.bucket, "Key": check_key(key),
                    "ResponseContentDisposition": f'attachment; filename="{safe}"',
                    "ResponseContentType": "application/pdf"},
        )


@lru_cache
def _build(backend: str, upload_dir: str, bucket: str | None, region: str,
           endpoint: str | None, kms: str | None) -> Storage:
    if backend == "s3":
        assert bucket
        return S3Storage(bucket, region, endpoint, kms)
    return LocalStorage(upload_dir)


def get_storage() -> Storage:
    s = settings
    return _build(s.storage_backend, s.upload_dir, s.s3_bucket, s.aws_region,
                  s.aws_endpoint_url, s.s3_kms_key_id)
