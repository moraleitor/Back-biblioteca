import io
import os
import shutil

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from common import registry, store
from services.ai.app import create_app as ai_app
from services.auth.app import create_app as auth_app
from services.backup.app import create_app as backup_app
from services.gateway.app import create_app as gateway_app
from services.library.app import create_app as library_app
from services.notes.app import create_app as notes_app
from services.ocr.app import create_app as ocr_app

HAS_TESSERACT = shutil.which("tesseract") is not None


PG_URL = os.getenv("PG_TEST_URL")  # si existe, las pruebas corren contra PostgreSQL real


def _reset_postgres():
    import psycopg
    with psycopg.connect(os.getenv("PG_RESET_URL", PG_URL), autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS users, books, pages, highlights, snapshots CASCADE")


@pytest.fixture
def apps(tmp_path, monkeypatch):
    if PG_URL:
        _reset_postgres()
        monkeypatch.setenv("DATABASE_URL", PG_URL)
    p = (lambda n: None) if PG_URL else (lambda n: str(tmp_path / f"{n}.db"))
    built = {
        "auth": auth_app(p("auth")),
        "library": library_app(p("library")),
        "notes": notes_app(p("notes")),
        "ocr": ocr_app(),
        "ai": ai_app(),
        "backup": backup_app(p("backup")),
    }
    registry.use_apps(built)
    yield built
    registry._transports.clear()
    store.close_all()


@pytest.fixture
def gw(apps):
    return TestClient(gateway_app())


def make_user(client: TestClient, email="ana@correo.com", password="clave-segura-1"):
    r = client.post("/api/auth/register", json={"email": email, "name": "Ana", "password": password})
    assert r.status_code == 201, r.text
    t = client.post("/api/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {t}"}


@pytest.fixture
def auth(gw):
    return make_user(gw)


def text_image(text="Hello World", size=(900, 260), font_size=64, fmt="PNG") -> bytes:
    img = Image.new("RGB", size, "white")
    ImageDraw.Draw(img).text((30, 80), text, fill="black", font=ImageFont.load_default(size=font_size))
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()
