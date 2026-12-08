"""Servicio de autenticación: registro, inicio de sesión y perfil."""
import re
import time

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from common.security import create_token, current_user_id, hash_password, verify_password
from common.store import Db, IntegrityError, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterIn(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=8, max_length=128)


class LoginIn(BaseModel):
    email: str
    password: str


MAX_FAILS, WINDOW = 8, 15 * 60  # intentos fallidos por correo en 15 minutos


def create_app(db_path: str | None = None) -> FastAPI:
    db = Db(db_path, SCHEMA, "auth")
    fails: dict[str, list[float]] = {}
    app = FastAPI(title="Servicio de autenticación")

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "auth", "db": db.kind}

    @app.post("/register", status_code=201)
    def register(body: RegisterIn):
        email = body.email.strip().lower()
        if not EMAIL_RE.match(email):
            raise HTTPException(422, "Correo electrónico no válido")
        try:
            uid = db.execute(
                "INSERT INTO users (email, name, password_hash, created_at) VALUES (?,?,?,?)",
                (email, body.name.strip(), hash_password(body.password), now()),
            )
        except IntegrityError:
            raise HTTPException(409, "Ya existe una cuenta con ese correo")
        return {"id": uid, "email": email, "name": body.name.strip()}

    @app.post("/login")
    def login(body: LoginIn):
        email = body.email.strip().lower()
        recent = [t for t in fails.get(email, []) if time.time() - t < WINDOW]
        if len(recent) >= MAX_FAILS:
            raise HTTPException(429, "Demasiados intentos. Espera unos minutos e inténtalo de nuevo")
        user = db.one("SELECT * FROM users WHERE email = ?", (email,))
        if not user or not verify_password(body.password, user["password_hash"]):
            fails[email] = recent + [time.time()]
            raise HTTPException(401, "Correo o contraseña incorrectos")
        fails.pop(email, None)
        return {"access_token": create_token(user["id"], user["email"]), "token_type": "bearer"}

    @app.get("/me")
    def me(user_id: int = Depends(current_user_id)):
        user = db.one("SELECT id, email, name, created_at FROM users WHERE id = ?", (user_id,))
        if not user:
            raise HTTPException(404, "Usuario no encontrado")
        return user

    return app
