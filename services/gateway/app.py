"""API Gateway: punto único de entrada. Verifica el token, enruta a cada microservicio
y orquesta el flujo «foto → texto → página de la biblioteca»."""
import os
import re

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from common import registry
from common.security import COOKIE_NAME, TOKEN_HOURS, decode_token

SERVICES = ["auth", "library", "notes", "ocr", "ai", "backup"]
PUBLIC = {("auth", "register"), ("auth", "login")}
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


def create_app() -> FastAPI:
    if os.getenv("VERCEL") and not os.getenv("JWT_SECRET"):
        raise RuntimeError("Falta JWT_SECRET en producción: sin él los tokens serían falsificables")
    app = FastAPI(title="API Gateway – Tu biblioteca física en digital")
    # Con cookies (credentials) el navegador exige orígenes explícitos, no "*".
    origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip() and o.strip() != "*"]
    origins.append("https://ui-biblioteca.vercel.app")
    app.add_middleware(CORSMiddleware, allow_origins=origins,
                       allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?$",
                       allow_credentials=True, allow_methods=["*"],
                       allow_headers=["Authorization", "Content-Type", "X-Requested-With"])

    def auth_header(request: Request) -> str:
        """Devuelve el encabezado Authorization: del propio encabezado o de la cookie de sesión.

        La cookie por sí sola no basta en peticiones que modifican datos: se exige además el
        encabezado X-Requested-With (fuerza una comprobación CORS previa y evita CSRF)."""
        header = request.headers.get("authorization")
        if header and header.lower().startswith("bearer "):
            decode_token(header.split(" ", 1)[1].strip())
            return header
        cookie = request.cookies.get(COOKIE_NAME)
        if not cookie:
            raise HTTPException(401, "Falta el token de autenticación")
        if request.method not in ("GET", "HEAD", "OPTIONS") and not request.headers.get("x-requested-with"):
            raise HTTPException(403, "Petición no permitida")
        decode_token(cookie)
        return f"Bearer {cookie}"

    def set_session(response: Response, token: str) -> None:
        response.set_cookie(COOKIE_NAME, token, max_age=TOKEN_HOURS * 3600, httponly=True,
                            secure=os.getenv("COOKIE_SECURE", "1") == "1",
                            samesite=os.getenv("COOKIE_SAMESITE", "none"), path="/")

    @app.get("/health")
    async def health():
        status = {}
        database = "desconocida"
        for name in SERVICES:
            try:
                async with registry.client(name, timeout=3) as c:
                    r = await c.get("/health")
                    status[name] = "ok" if r.status_code == 200 else "error"
                    if name == "auth" and r.status_code == 200:
                        database = r.json().get("db", database)
            except Exception:
                status[name] = "down"
        return {"status": "ok" if all(v == "ok" for v in status.values()) else "degraded", "database": database, "services": status}

    @app.post("/api/scan", status_code=201)
    async def scan(request: Request, file: UploadFile = File(...), book_id: int = Form(...),
                   page_number: int | None = Form(default=None)):
        auth = auth_header(request)
        headers = registry.forward_headers(auth)
        raw = await file.read()
        try:
            async with registry.client("ocr", timeout=60) as c:
                ocr = await c.post("/extract", headers=headers,
                                   files={"file": (file.filename or "page.png", raw, file.content_type or "image/png")})
        except Exception:
            raise HTTPException(503, "El servicio OCR no responde")
        if ocr.status_code != 200:
            raise HTTPException(ocr.status_code, ocr.json().get("detail", "Error de OCR"))
        result = ocr.json()
        if not result["text"].strip():
            raise HTTPException(422, "No se detectó texto en la imagen. Prueba con mejor luz y enfoque.")
        payload = {"text": result["text"], "source": "ocr"}
        if page_number:
            payload["page_number"] = page_number
        try:
            async with registry.client("library") as c:
                page = await c.post(f"/books/{book_id}/pages", headers=headers, json=payload)
        except Exception:
            raise HTTPException(503, "El servicio de biblioteca no responde")
        if page.status_code != 201:
            raise HTTPException(page.status_code, page.json().get("detail", "No se pudo guardar la página"))
        return {"page": page.json(), "ocr": {"confidence": result["confidence"], "language": result["language"]}}

    @app.post("/api/auth/logout")
    async def logout(response: Response):
        response.delete_cookie(COOKIE_NAME, path="/", secure=os.getenv("COOKIE_SECURE", "1") == "1",
                               samesite=os.getenv("COOKIE_SAMESITE", "none"))
        return {"ok": True}

    async def notes_call(method: str, path: str, auth: str, **kw) -> None:
        """Orquestación entre servicios; si notas no responde, no se rompe la operación principal."""
        try:
            async with registry.client("notes", timeout=15) as c:
                await c.request(method, path, headers=registry.forward_headers(auth), **kw)
        except Exception:
            pass

    async def book_page_ids(book_id: str, auth: str) -> list[int]:
        try:
            async with registry.client("library", timeout=15) as c:
                r = await c.get(f"/books/{book_id}/pages", headers=registry.forward_headers(auth))
            return [p["id"] for p in r.json()] if r.status_code == 200 else []
        except Exception:
            return []

    @app.api_route("/api/{service}/{path:path}", methods=METHODS)
    async def proxy(service: str, path: str, request: Request):
        if service not in SERVICES:
            raise HTTPException(404, "Servicio desconocido")
        headers = {k: v for k, v in request.headers.items() if k.lower() == "content-type"}
        if (service, path) not in PUBLIC:
            headers["authorization"] = auth_header(request)
        body = await request.body()
        doomed = []
        m_book = re.fullmatch(r"books/(\d+)", path)
        if service == "library" and request.method == "DELETE" and m_book:
            doomed = await book_page_ids(m_book.group(1), headers["authorization"])
        try:
            async with registry.client(service, timeout=60) as c:
                r = await c.request(request.method, "/" + path, params=dict(request.query_params),
                                    content=body, headers=headers)
        except Exception:
            raise HTTPException(503, f"El servicio {service} no está disponible")
        if service == "library" and r.status_code < 300:
            m_page = re.fullmatch(r"pages/(\d+)", path)
            if request.method == "DELETE" and m_book:  # libro borrado: limpiar subrayados de sus páginas
                for pid in doomed:
                    await notes_call("DELETE", f"/pages/{pid}/highlights", headers["authorization"])
            elif request.method == "DELETE" and m_page:
                await notes_call("DELETE", f"/pages/{m_page.group(1)}/highlights", headers["authorization"])
            elif request.method == "PUT" and m_page:  # texto editado: reubicar/limpiar subrayados
                await notes_call("POST", f"/pages/{m_page.group(1)}/reconcile", headers["authorization"],
                                 json={"text": r.json().get("text", "")})
        out = Response(content=r.content, status_code=r.status_code, media_type=r.headers.get("content-type"))
        if (service, path) == ("auth", "login") and r.status_code == 200:
            set_session(out, r.json()["access_token"])
        return out

    return app
