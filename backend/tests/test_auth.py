from tests.conftest import ADMIN


def test_status_reports_setup_required_on_fresh_install(client):
    body = client.get("/api/auth/status").json()
    assert body == {"setupRequired": True, "setupTokenRequired": False, "authenticated": False, "user": None}


def test_setup_creates_admin_and_logs_in(client):
    response = client.post("/api/auth/setup", json=ADMIN)
    assert response.status_code == 201
    assert response.json()["isAdmin"] is True

    body = client.get("/api/auth/status").json()
    assert body["setupRequired"] is False
    assert body["authenticated"] is True
    assert body["user"]["email"] == ADMIN["email"]


def test_setup_only_allowed_once(admin_client):
    response = admin_client.post(
        "/api/auth/setup", json={"email": "second@example.com", "password": "another-long-password"}
    )
    assert response.status_code == 409


def test_setup_rejects_weak_password(client):
    response = client.post("/api/auth/setup", json={"email": "a@example.com", "password": "short"})
    assert response.status_code == 400
    assert client.get("/api/auth/status").json()["setupRequired"] is True


def test_session_cookie_is_httponly(client):
    response = client.post("/api/auth/setup", json=ADMIN)
    cookie_header = response.headers["set-cookie"].lower()
    assert "mpm_session=" in cookie_header
    assert "httponly" in cookie_header
    assert "samesite=lax" in cookie_header


def test_logout_then_login(admin_client):
    assert admin_client.post("/api/auth/logout").status_code == 204
    assert admin_client.get("/api/auth/me").status_code == 401

    bad = admin_client.post("/api/auth/login", json={"email": ADMIN["email"], "password": "wrong-password!"})
    assert bad.status_code == 401

    good = admin_client.post("/api/auth/login", json={"email": ADMIN["email"].upper(), "password": ADMIN["password"]})
    assert good.status_code == 200
    assert admin_client.get("/api/auth/me").json()["email"] == ADMIN["email"]


def test_login_is_rate_limited(admin_client):
    admin_client.post("/api/auth/logout")
    for _ in range(10):
        admin_client.post("/api/auth/login", json={"email": ADMIN["email"], "password": "wrong-password!"})
    blocked = admin_client.post("/api/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert blocked.status_code == 429


def test_api_token_lifecycle(admin_client):
    created = admin_client.post("/api/auth/tokens", json={"name": "cli"})
    assert created.status_code == 201
    token = created.json()["token"]
    assert token.startswith("mpm_")

    listed = admin_client.get("/api/auth/tokens").json()
    assert [t["name"] for t in listed] == ["cli"]
    assert "token" not in listed[0]

    # Bearer auth works without the cookie.
    admin_client.cookies.clear()
    assert admin_client.get("/api/auth/me").status_code == 401
    me = admin_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200

    headers = {"Authorization": f"Bearer {token}"}
    assert admin_client.delete(f"/api/auth/tokens/{created.json()['id']}", headers=headers).status_code == 204
    assert admin_client.get("/api/auth/me", headers=headers).status_code == 401
