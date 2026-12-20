import io

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.storage import LocalStorage, S3Storage, StorageError
from tests.aws_fixtures import BUCKET, REGION, aws  # noqa: F401  (fixture)

TENANT = "11111111-1111-1111-1111-111111111111"
KEY = f"{TENANT}/22222222-2222-2222-2222-222222222222.pdf"


@pytest.mark.parametrize("bad", [
    "../../etc/passwd", f"{TENANT}/../x.pdf", f"{TENANT}/file.pdf", "a/b.pdf", f"/{KEY}", KEY + "/x",
])
def test_invalid_keys_are_rejected(tmp_path, bad):
    with pytest.raises(StorageError):
        LocalStorage(str(tmp_path)).get_bytes(bad, 10)


def test_local_roundtrip(tmp_path):
    st = LocalStorage(str(tmp_path))
    st.put(KEY, io.BytesIO(b"%PDF-1.4 hello"))
    assert st.get_bytes(KEY, 100) == b"%PDF-1.4 hello"
    st.delete(KEY)
    assert not (tmp_path / KEY).exists()


def test_s3_roundtrip_is_encrypted_and_in_canada(aws):
    st = S3Storage(BUCKET, REGION, None, kms_key_id=None)
    st.put(KEY, io.BytesIO(b"%PDF-1.4 hello"))
    head = aws.s3.head_object(Bucket=BUCKET, Key=KEY)
    assert head["ServerSideEncryption"] == "AES256"  # chiffré au repos à chaque écriture
    assert st.get_bytes(KEY, 100) == b"%PDF-1.4 hello"
    with pytest.raises(Exception):
        st.get_bytes(KEY, 3)  # trop gros
    url = st.presigned_get_url(KEY, 'my "evil".pdf', 60)
    assert BUCKET in url and "X-Amz-Expires=60" in url and "X-Amz-Signature" in url
    st.delete(KEY)


def _prod(**over):
    base = dict(_env_file=None, database_url="postgresql+psycopg://x", jwt_secret="x" * 32,
                env="production", storage_backend="s3", s3_bucket="b",
                queue_backend="sqs", sqs_queue_url="https://sqs/q", aws_region="ca-central-1")
    return Settings(**{**base, **over})


def test_production_enforces_canadian_region_and_aws_backends():
    _prod()  # configuration valide
    with pytest.raises(ValidationError):
        _prod(aws_region="us-east-1")
    with pytest.raises(ValidationError):
        _prod(storage_backend="local")
    with pytest.raises(ValidationError):
        _prod(queue_backend="none")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="x", jwt_secret="x" * 32, storage_backend="s3")  # bucket manquant
