"""Servicio de notas y subrayados. Valida las páginas consultando al servicio de biblioteca."""
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from common import registry
from common.security import current_user_id
from common.store import Db, IntegrityError, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS highlights (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  page_id INTEGER NOT NULL,
  start INTEGER NOT NULL,
  "end" INTEGER NOT NULL,
  color TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  snippet TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hl_page ON highlights(page_id);
"""
COLORS = "yellow|green|blue|pink"


class HighlightIn(BaseModel):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    color: str = Field(default="yellow", pattern=f"^({COLORS})$")
    note: str = Field(default="", max_length=1000)


class Reconcile(BaseModel):
    text: str = Field(max_length=50_000)


class NoteUpdate(BaseModel):
    note: str = Field(max_length=1000)


def create_app(db_path: str | None = None) -> FastAPI:
    db = Db(db_path, SCHEMA, "notes")
    app = FastAPI(title="Servicio de notas")

    async def fetch_page(page_id: int, authorization: str | None) -> dict:
        try:
            async with registry.client("library") as c:
                r = await c.get(f"/pages/{page_id}", headers=registry.forward_headers(authorization))
        except Exception:
            raise HTTPException(503, "El servicio de biblioteca no responde")
        if r.status_code == 404:
            raise HTTPException(404, "Página no encontrada")
        if r.status_code != 200:
            raise HTTPException(r.status_code, "No se pudo validar la página")
        return r.json()

    def out(row: dict) -> dict:
        return {"id": row["id"], "page_id": row["page_id"], "start": row["start"], "end": row["end"],
                "color": row["color"], "note": row["note"], "snippet": row["snippet"], "created_at": row["created_at"]}

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "notes"}

    @app.post("/pages/{page_id}/highlights", status_code=201)
    async def create_highlight(page_id: int, body: HighlightIn, uid: int = Depends(current_user_id),
                               authorization: str | None = Header(default=None)):
        page = await fetch_page(page_id, authorization)
        if body.end <= body.start:
            raise HTTPException(422, "El fin del subrayado debe ser mayor que el inicio")
        if body.end > len(page["text"]):
            raise HTTPException(422, "El subrayado se sale del texto de la página")
        clash = db.one('SELECT id FROM highlights WHERE page_id = ? AND user_id = ? AND start < ? AND "end" > ?',
                       (page_id, uid, body.end, body.start))
        if clash:
            raise HTTPException(409, "Ese fragmento se cruza con otro subrayado")
        hid = db.execute(
            'INSERT INTO highlights (user_id, page_id, start, "end", color, note, snippet, created_at) VALUES (?,?,?,?,?,?,?,?)',
            (uid, page_id, body.start, body.end, body.color, body.note, page["text"][body.start : body.end], now()),
        )
        return out(db.one("SELECT * FROM highlights WHERE id = ?", (hid,)))

    @app.get("/pages/{page_id}/highlights")
    def page_highlights(page_id: int, uid: int = Depends(current_user_id)):
        rows = db.all('SELECT * FROM highlights WHERE page_id = ? AND user_id = ? ORDER BY start', (page_id, uid))
        return [out(r) for r in rows]

    @app.delete("/pages/{page_id}/highlights", status_code=204)
    def delete_page_highlights(page_id: int, uid: int = Depends(current_user_id)):
        """Borra los subrayados de una página (la usa el gateway al eliminar páginas/libros)."""
        db.execute("DELETE FROM highlights WHERE page_id = ? AND user_id = ?", (page_id, uid))

    @app.post("/pages/{page_id}/reconcile")
    def reconcile(page_id: int, body: Reconcile, uid: int = Depends(current_user_id)):
        """Tras editar el texto de una página: reubica cada subrayado donde sigue su fragmento
        y elimina los que ya no existen en el texto."""
        kept = moved = removed = 0
        taken: list[tuple[int, int]] = []
        for h in db.all('SELECT * FROM highlights WHERE page_id = ? AND user_id = ? ORDER BY start', (page_id, uid)):
            if body.text[h["start"]:h["end"]] == h["snippet"]:
                start, end = h["start"], h["end"]
            else:
                idx = body.text.find(h["snippet"])
                while idx >= 0 and any(idx < e and idx + len(h["snippet"]) > st for st, e in taken):
                    idx = body.text.find(h["snippet"], idx + 1)
                if idx < 0:
                    db.execute("DELETE FROM highlights WHERE id = ?", (h["id"],))
                    removed += 1
                    continue
                start, end = idx, idx + len(h["snippet"])
                db.execute('UPDATE highlights SET start = ?, "end" = ? WHERE id = ?', (start, end, h["id"]))
                moved += 1
                taken.append((start, end))
                continue
            kept += 1
            taken.append((start, end))
        return {"kept": kept, "moved": moved, "removed": removed}

    @app.get("/highlights")
    def all_highlights(page_id: int | None = Query(default=None), uid: int = Depends(current_user_id)):
        if page_id is not None:
            rows = db.all("SELECT * FROM highlights WHERE user_id = ? AND page_id = ? ORDER BY id", (uid, page_id))
        else:
            rows = db.all("SELECT * FROM highlights WHERE user_id = ? ORDER BY id", (uid,))
        return [out(r) for r in rows]

    @app.patch("/highlights/{hid}")
    def update_note(hid: int, body: NoteUpdate, uid: int = Depends(current_user_id)):
        if not db.one("SELECT id FROM highlights WHERE id = ? AND user_id = ?", (hid, uid)):
            raise HTTPException(404, "Subrayado no encontrado")
        db.execute("UPDATE highlights SET note = ? WHERE id = ?", (body.note, hid))
        return out(db.one("SELECT * FROM highlights WHERE id = ?", (hid,)))

    @app.delete("/highlights/{hid}", status_code=204)
    def delete_highlight(hid: int, uid: int = Depends(current_user_id)):
        if not db.one("SELECT id FROM highlights WHERE id = ? AND user_id = ?", (hid, uid)):
            raise HTTPException(404, "Subrayado no encontrado")
        db.execute("DELETE FROM highlights WHERE id = ?", (hid,))

    return app
