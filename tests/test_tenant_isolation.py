"""Le coeur de la sécurité multi-clients : ces tests ne doivent JAMAIS échouer."""
from sqlalchemy import text

from app.config import settings
from app.db import SessionLocal, tenant_session
from tests.conftest import PDF


def upload(client, headers, name="contrat.pdf", data=PDF):
    return client.post("/documents", headers=headers, files={"file": (name, data, "application/pdf")})


def test_tenant_b_cannot_see_tenant_a_documents(client, tenant_a, tenant_b):
    ha, _ = tenant_a
    hb, _ = tenant_b
    r = upload(client, ha)
    assert r.status_code == 201
    doc_id = r.json()["id"]

    assert [d["id"] for d in client.get("/documents", headers=ha).json()] == [doc_id]
    assert client.get("/documents", headers=hb).json() == []
    assert client.get(f"/documents/{doc_id}", headers=ha).status_code == 200
    assert client.get(f"/documents/{doc_id}", headers=hb).status_code == 404


def test_rls_blocks_even_raw_sql(client, tenant_a, tenant_b):
    """Même une requête SQL brute SANS filtre ne voit que son propre client."""
    ha, _ = tenant_a
    hb, _ = tenant_b
    tid_a = client.get("/me", headers=ha).json()["tenant_id"]
    upload(client, ha)
    upload(client, hb)

    with tenant_session(tid_a) as s:
        tenants_seen = {r[0] for r in s.execute(text("SELECT DISTINCT tenant_id::text FROM documents"))}
    assert tenants_seen == {tid_a}


def test_no_tenant_context_returns_nothing(client, tenant_a):
    """Échec sécurisé : si le tenant n'est pas fixé, on ne voit RIEN (pas TOUT)."""
    upload(client, tenant_a[0])
    with SessionLocal() as s:
        assert s.execute(text("SELECT count(*) FROM documents")).scalar() == 0
        assert s.execute(text("SELECT count(*) FROM users")).scalar() == 0


def test_cannot_insert_row_for_another_tenant(client, tenant_a, tenant_b):
    import pytest
    from sqlalchemy.exc import DBAPIError
    tid_a = client.get("/me", headers=tenant_a[0]).json()["tenant_id"]
    tid_b = client.get("/me", headers=tenant_b[0]).json()["tenant_id"]
    with pytest.raises(DBAPIError):
        with tenant_session(tid_a) as s:
            s.execute(text("INSERT INTO audit_log (tenant_id, action) VALUES (:t, 'evil')"), {"t": tid_b})


def test_audit_log_is_append_only(client, tenant_a):
    import pytest
    from sqlalchemy.exc import DBAPIError
    tid = client.get("/me", headers=tenant_a[0]).json()["tenant_id"]
    upload(client, tenant_a[0])
    with tenant_session(tid) as s:
        actions = [r[0] for r in s.execute(text("SELECT action FROM audit_log ORDER BY id"))]
    assert "tenant.signup" in actions and "document.upload" in actions
    with pytest.raises(DBAPIError):
        with tenant_session(tid) as s:
            s.execute(text("DELETE FROM audit_log"))


def test_rejects_non_pdf_oversize_and_empty(client, tenant_a, monkeypatch):
    h, _ = tenant_a
    assert upload(client, h, "evil.pdf", b"MZ\x90\x00 not a pdf").status_code == 415
    assert upload(client, h, "empty.pdf", b"").status_code in (400, 415)
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    assert upload(client, h, "big.pdf", PDF).status_code == 413


def test_filename_path_traversal_is_neutralised(client, tenant_a):
    r = upload(client, tenant_a[0], "../../etc/passwd.pdf")
    assert r.status_code == 201 and r.json()["filename"] == "passwd.pdf"
