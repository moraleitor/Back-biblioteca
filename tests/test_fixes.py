"""Regresiones de los bugs corregidos: limpieza entre servicios, subrayados, búsqueda, límite de login y fotos."""
import pytest

from tests.conftest import HAS_TESSERACT, make_user, text_image


def setup_page(gw, auth, text="El gato negro duerme. La casa es grande."):
    book = gw.post("/api/library/books", json={"title": "Libro"}, headers=auth).json()
    page = gw.post(f"/api/library/books/{book['id']}/pages", json={"text": text}, headers=auth).json()
    return book, page


def hl(gw, auth, page_id, start, end, **kw):
    return gw.post(f"/api/notes/pages/{page_id}/highlights", json={"start": start, "end": end, **kw}, headers=auth)


def all_hl(gw, auth):
    return gw.get("/api/notes/highlights", headers=auth).json()


def test_deleting_page_removes_its_highlights(gw, auth):
    _, page = setup_page(gw, auth)
    assert hl(gw, auth, page["id"], 3, 7).status_code == 201
    assert gw.delete(f"/api/library/pages/{page['id']}", headers=auth).status_code == 204
    assert all_hl(gw, auth) == []


def test_deleting_book_removes_highlights_of_all_pages(gw, auth):
    book, p1 = setup_page(gw, auth)
    p2 = gw.post(f"/api/library/books/{book['id']}/pages", json={"text": "Otra página con texto."}, headers=auth).json()
    hl(gw, auth, p1["id"], 0, 2)
    hl(gw, auth, p2["id"], 0, 4)
    assert gw.delete(f"/api/library/books/{book['id']}", headers=auth).status_code == 204
    assert all_hl(gw, auth) == []


def test_editing_text_relocates_or_drops_highlights(gw, auth):
    _, page = setup_page(gw, auth, "El gato negro duerme. La casa es grande.")
    keep = hl(gw, auth, page["id"], 3, 7).json()      # «gato»
    lost = hl(gw, auth, page["id"], 25, 35, color="green").json()  # «casa es gra»
    new_text = "Hoy: el gato negro duerme. Fin."
    assert gw.put(f"/api/library/pages/{page['id']}", json={"text": new_text}, headers=auth).status_code == 200
    rows = {h["id"]: h for h in all_hl(gw, auth)}
    assert lost["id"] not in rows
    moved = rows[keep["id"]]
    assert new_text[moved["start"]:moved["end"]] == moved["snippet"] == "gato"


def test_overlapping_highlights_are_rejected(gw, auth):
    _, page = setup_page(gw, auth)
    assert hl(gw, auth, page["id"], 3, 9).status_code == 201
    assert hl(gw, auth, page["id"], 5, 12).status_code == 409
    assert hl(gw, auth, page["id"], 9, 12).status_code == 201   # contiguos sí


def test_search_treats_wildcards_literally(gw, auth):
    book, _ = setup_page(gw, auth, "Subió un 50% este año")
    gw.post(f"/api/library/books/{book['id']}/pages", json={"text": "texto sin símbolos especiales"}, headers=auth)
    hits = gw.get("/api/library/search", params={"q": "0%"}, headers=auth).json()
    assert len(hits) == 1 and "50%" in hits[0]["snippet"]
    assert gw.get("/api/library/search", params={"q": "a_"}, headers=auth).json() == []


def test_login_is_throttled_after_repeated_failures(gw, auth):
    for _ in range(8):
        assert gw.post("/api/auth/login", json={"email": "ana@correo.com", "password": "mala-clave-1"}).status_code == 401
    assert gw.post("/api/auth/login", json={"email": "ana@correo.com", "password": "mala-clave-1"}).status_code == 429
    assert gw.post("/api/auth/login", json={"email": "ana@correo.com", "password": "clave-segura-1"}).status_code == 429


@pytest.mark.skipif(not HAS_TESSERACT, reason="Tesseract no instalado")
def test_scan_never_stores_the_photo(gw, auth, tmp_path):
    book, _ = setup_page(gw, auth)
    img = text_image("Privacidad total")
    r = gw.post("/api/scan", data={"book_id": book["id"]}, files={"file": ("foto.png", img, "image/png")}, headers=auth)
    assert r.status_code == 201 and "privacidad" in r.json()["page"]["text"].lower()
    assert set(r.json()["page"]) >= {"text", "source"} and "image" not in r.json()["page"]
    for f in tmp_path.rglob("*"):
        if f.is_file():
            blob = f.read_bytes()
            assert img not in blob and b"\x89PNG" not in blob, f"se guardó la foto en {f.name}"


def test_gateway_refuses_default_secret_on_vercel(monkeypatch):
    from services.gateway.app import create_app
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        create_app()
