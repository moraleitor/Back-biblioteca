"""Sesión persistente con cookie httpOnly + protección CSRF."""
from tests.conftest import make_user


def login(gw, email="ana@correo.com", password="clave-segura-1"):
    gw.post("/api/auth/register", json={"email": email, "name": "Ana", "password": password})
    return gw.post("/api/auth/login", json={"email": email, "password": password})


def test_login_sets_httponly_cookie(gw, monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "0")
    r = login(gw)
    assert r.status_code == 200 and r.json()["access_token"]
    sc = r.headers["set-cookie"].lower()
    assert "biblioteca_session=" in sc and "httponly" in sc and "max-age=" in sc


def test_cookie_alone_authenticates_reads(gw, monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "0")
    login(gw)
    assert gw.get("/api/auth/me").json()["email"] == "ana@correo.com"
    assert gw.get("/api/library/books").status_code == 200


def test_cookie_writes_need_custom_header(gw, monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "0")
    login(gw)
    assert gw.post("/api/library/books", json={"title": "Libro"}).status_code == 403
    ok = gw.post("/api/library/books", json={"title": "Libro"}, headers={"X-Requested-With": "biblioteca"})
    assert ok.status_code == 201


def test_logout_clears_session(gw, monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "0")
    login(gw)
    gw.post("/api/auth/logout", headers={"X-Requested-With": "biblioteca"})
    gw.cookies.clear()
    assert gw.get("/api/auth/me").status_code == 401


def test_bearer_still_works_without_cookie(gw):
    h = make_user(gw)
    gw.cookies.clear()
    assert gw.get("/api/auth/me", headers=h).status_code == 200
    assert gw.get("/api/auth/me").status_code == 401
