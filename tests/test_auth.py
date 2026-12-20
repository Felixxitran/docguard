from tests.conftest import PASSWORD, make_tenant


def test_signup_login_me(client):
    headers, email = make_tenant(client)
    r = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200
    me = client.get("/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.status_code == 200 and me.json()["role"] == "admin"


def test_wrong_password_and_unknown_user_look_identical(client):
    _, email = make_tenant(client)
    bad_pw = client.post("/auth/login", json={"email": email, "password": "wrong-password-xx"})
    unknown = client.post("/auth/login", json={"email": "nobody@example.com", "password": "wrong-password-xx"})
    assert bad_pw.status_code == unknown.status_code == 401
    assert bad_pw.json() == unknown.json()


def test_duplicate_email_rejected(client):
    _, email = make_tenant(client)
    r = client.post("/auth/signup", json={"organization": "Other", "email": email, "password": PASSWORD})
    assert r.status_code == 409


def test_weak_password_rejected(client):
    r = client.post("/auth/signup", json={"organization": "X Org", "email": "x@example.com", "password": "short"})
    assert r.status_code == 422


def test_missing_or_garbage_token(client):
    assert client.get("/me").status_code == 401
    assert client.get("/me", headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401


def test_viewer_cannot_upload_but_can_list(client, tenant_a):
    import uuid
    VIEWER_EMAIL = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    headers, _ = tenant_a
    r = client.post("/users", headers=headers, json={
        "email": VIEWER_EMAIL, "password": PASSWORD, "role": "viewer"})
    assert r.status_code == 201
    login = client.post("/auth/login", json={"email": VIEWER_EMAIL, "password": PASSWORD})
    vh = {"Authorization": f"Bearer {login.json()['access_token']}"}
    up = client.post("/documents", headers=vh, files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")})
    assert up.status_code == 403
    assert client.get("/documents", headers=vh).status_code == 200
