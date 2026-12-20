"""Pipeline complet : upload -> S3 -> SQS -> worker -> texte en base (RLS appliquée)."""
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app import jobs, worker
from app.config import settings
from app.db import tenant_session
from app.jobs import Message
from tests.aws_fixtures import aws  # noqa: F401  (fixture)
from tests.conftest import PASSWORD
from tests.pdfs import blank_pdf, text_pdf


def upload(client, headers, data, name="contrat.pdf"):
    r = client.post("/documents", headers=headers, files={"file": (name, data, "application/pdf")})
    assert r.status_code == 201, r.text
    return r.json()


def status_of(client, headers, doc_id):
    return client.get(f"/documents/{doc_id}", headers=headers).json()


def tid(client, headers):
    return client.get("/me", headers=headers).json()["tenant_id"]


def viewer_headers(client, admin_headers):
    email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    assert client.post("/users", headers=admin_headers,
                       json={"email": email, "password": PASSWORD, "role": "viewer"}).status_code == 201
    token = client.post("/auth/login", json={"email": email, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_full_pipeline_extracts_text(client, tenant_a, aws):
    h, _ = tenant_a
    doc = upload(client, h, text_pdf(["Hello DocGuard", "Termination clause"]))
    assert doc["status"] == "queued"
    # le fichier est bien dans S3, sous le dossier du client
    assert aws.s3.list_objects_v2(Bucket=aws.bucket, Prefix=tid(client, h))["KeyCount"] == 1

    assert worker.run_once() == 1
    d = status_of(client, h, doc["id"])
    assert d["status"] == "extracted" and d["page_count"] == 2 and d["error"] is None

    body = client.get(f"/documents/{doc['id']}/text", headers=h).json()
    assert [p["page_number"] for p in body["pages"]] == [1, 2]
    assert "Hello DocGuard" in body["pages"][0]["text"]

    with tenant_session(tid(client, h)) as s:
        actions = [r[0] for r in s.execute(text("SELECT action FROM audit_log ORDER BY id"))]
    assert {"document.upload", "document.extracted", "document.text_read"} <= set(actions)


def test_duplicate_delivery_is_idempotent(client, tenant_a, aws):
    h, _ = tenant_a
    doc = upload(client, h, text_pdf(["Only page"]))
    t = tid(client, h)
    assert worker.run_once() == 1
    # SQS peut livrer deux fois : on rejoue le même message
    jobs.get_queue().enqueue_extraction(uuid.UUID(t), uuid.UUID(doc["id"]))
    assert worker.run_once() == 1
    with tenant_session(t) as s:
        assert s.execute(text("SELECT count(*) FROM document_pages")).scalar() == 1
    assert status_of(client, h, doc["id"])["status"] == "extracted"


def test_corrupt_pdf_fails_permanently_then_reprocess_is_allowed(client, tenant_a, aws):
    h, _ = tenant_a
    doc = upload(client, h, b"%PDF-1.4\nnot really a pdf")
    worker.run_once()
    d = status_of(client, h, doc["id"])
    assert d["status"] == "failed" and d["error"] == "invalid_pdf"
    assert client.get(f"/documents/{doc['id']}/text", headers=h).status_code == 409

    r = client.post(f"/documents/{doc['id']}/reprocess", headers=h)
    assert r.status_code == 202 and r.json()["status"] == "queued"
    worker.run_once()
    assert status_of(client, h, doc["id"])["status"] == "failed"  # toujours corrompu


def test_scanned_pdf_without_text_is_reported(client, tenant_a, aws):
    h, _ = tenant_a
    doc = upload(client, h, blank_pdf())
    worker.run_once()
    assert status_of(client, h, doc["id"])["error"] == "no_text_layer"


def test_tampered_object_is_detected(client, tenant_a, aws):
    h, _ = tenant_a
    doc = upload(client, h, text_pdf(["original"]))
    with tenant_session(tid(client, h)) as s:
        key = s.execute(text("SELECT storage_key FROM documents")).scalar()
    aws.s3.put_object(Bucket=aws.bucket, Key=key, Body=text_pdf(["tampered"]))  # fichier modifié hors de l'API
    worker.run_once()
    assert status_of(client, h, doc["id"])["error"] == "integrity_check_failed"


def test_forged_message_cannot_cross_tenants(client, tenant_a, tenant_b, aws):
    ha, _ = tenant_a
    hb, _ = tenant_b
    doc = upload(client, ha, text_pdf(["secret of A"]))
    aws.sqs.purge_queue(QueueUrl=aws.queue_url)
    # message forgé : document de A avec l'identité du client B
    jobs.get_queue().enqueue_extraction(uuid.UUID(tid(client, hb)), uuid.UUID(doc["id"]))
    assert worker.run_once() == 1
    assert status_of(client, ha, doc["id"])["status"] == "queued"  # intact : la RLS l'a caché au traitement de B
    assert client.get(f"/documents/{doc['id']}/text", headers=hb).status_code == 404


def test_tenant_b_cannot_read_text_or_url(client, tenant_a, tenant_b, aws):
    ha, _ = tenant_a
    hb, _ = tenant_b
    doc = upload(client, ha, text_pdf(["confidential"]))
    worker.run_once()
    assert client.get(f"/documents/{doc['id']}/text", headers=ha).status_code == 200
    for path in ("text", "download-url"):
        assert client.get(f"/documents/{doc['id']}/{path}", headers=hb).status_code == 404
    assert client.post(f"/documents/{doc['id']}/reprocess", headers=hb).status_code == 404


def test_pages_table_is_isolated_by_rls_and_composite_fk(client, tenant_a, tenant_b, aws):
    ha, _ = tenant_a
    hb, _ = tenant_b
    doc = upload(client, ha, text_pdf(["page"]))
    worker.run_once()
    ta, tb = tid(client, ha), tid(client, hb)
    with tenant_session(tb) as s:  # SQL brut, sans filtre, côté client B
        assert s.execute(text("SELECT count(*) FROM document_pages")).scalar() == 0
    with tenant_session(ta) as s:
        assert s.execute(text("SELECT count(*) FROM document_pages")).scalar() == 1
    # B ne peut pas rattacher une page au document de A (RLS + clé étrangère composite)
    with pytest.raises(DBAPIError):
        with tenant_session(tb) as s:
            s.execute(text("INSERT INTO document_pages (tenant_id, document_id, page_number, text, char_count) "
                           "VALUES (:t, :d, 99, 'x', 1)"), {"t": tb, "d": doc["id"]})


def test_roles_and_download_url(client, tenant_a, aws):
    h, _ = tenant_a
    doc = upload(client, h, text_pdf(["x"]))
    worker.run_once()
    v = viewer_headers(client, h)
    assert client.get(f"/documents/{doc['id']}/text", headers=v).status_code == 200  # lecture seule OK
    assert client.post(f"/documents/{doc['id']}/reprocess", headers=v).status_code == 403
    r = client.get(f"/documents/{doc['id']}/download-url", headers=v)
    assert r.status_code == 200 and r.json()["expires_in"] == settings.presigned_url_ttl_seconds
    assert "X-Amz-Signature" in r.json()["url"]
    assert client.get(f"/documents/{doc['id']}/download-url").status_code == 401


def test_enqueue_failure_keeps_document_and_allows_reprocess(client, tenant_a, aws, monkeypatch):
    h, _ = tenant_a
    q = jobs.get_queue()
    with monkeypatch.context() as m:  # panne SQS limitée à l'upload
        m.setattr(q, "enqueue_extraction", lambda *a: (_ for _ in ()).throw(RuntimeError("SQS down")))
        doc = upload(client, h, text_pdf(["still saved"]))
    assert doc["status"] == "uploaded"  # fichier + ligne conservés
    r = client.post(f"/documents/{doc['id']}/reprocess", headers=h)
    assert r.status_code == 202
    assert worker.run_once() == 1
    assert status_of(client, h, doc["id"])["status"] == "extracted"


def test_upload_rolled_back_cleans_storage(client, tenant_a, aws, monkeypatch):
    h, _ = tenant_a
    monkeypatch.setattr("app.routers.documents.audit.record",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        client.post("/documents", headers=h, files={"file": ("a.pdf", text_pdf(["x"]), "application/pdf")})
    assert aws.s3.list_objects_v2(Bucket=aws.bucket).get("KeyCount", 0) == 0  # pas d'objet orphelin


# ---- Gestion des erreurs du worker (file simulée pour contrôler receive_count) ----------

class FakeQueue:
    enabled = True

    def __init__(self):
        self.deleted, self.retried = [], []

    def delete(self, msg): self.deleted.append(msg)
    def retry_later(self, msg, delay): self.retried.append((msg, delay))


class BrokenStorage:
    def get_bytes(self, key, max_bytes): raise ConnectionError("S3 unreachable")


def _message(client, headers, receive_count):
    doc = upload(client, headers, text_pdf(["x"]))
    body = json.dumps({"tenant_id": tid(client, headers), "document_id": doc["id"]})
    return doc, Message("rh", body, receive_count)


def test_transient_error_retries_with_backoff_then_fails(client, tenant_a, aws):
    h, _ = tenant_a
    q = FakeQueue()
    doc, msg = _message(client, h, receive_count=1)
    worker.handle_message(msg, q, BrokenStorage())
    assert q.deleted == [] and q.retried[0][1] == 30  # message conservé, nouvel essai dans 30 s
    assert status_of(client, h, doc["id"])["status"] == "processing"

    msg.receive_count = settings.worker_max_attempts  # dernier essai
    worker.handle_message(msg, q, BrokenStorage())
    assert q.deleted == [msg]
    d = status_of(client, h, doc["id"])
    assert d["status"] == "failed" and d["error"] == "processing_error"


def test_poison_message_is_dropped(aws):
    q = FakeQueue()
    msg = Message("rh", "not json at all", 1)
    worker.handle_message(msg, q)
    assert q.deleted == [msg]
