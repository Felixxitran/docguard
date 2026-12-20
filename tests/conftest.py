import os
import tempfile
import uuid

# Variables d'environnement AVANT d'importer l'app
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://app_user:app_password_change_me@localhost:5432/docguard")
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-123")
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp()

import pytest
from fastapi.testclient import TestClient

from app.main import app

PASSWORD = "a-very-strong-password-123"
PDF = b"%PDF-1.4\n%fake pdf content for tests\n%%EOF"


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def make_tenant(client, name="Org"):
    """Crée une organisation et renvoie (en-têtes d'auth, email)."""
    email = f"admin-{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/auth/signup", json={"organization": name, "email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, email


@pytest.fixture
def tenant_a(client):
    return make_tenant(client, "Cabinet A")


@pytest.fixture
def tenant_b(client):
    return make_tenant(client, "Cabinet B")
