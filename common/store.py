"""Capa de persistencia: SQLite (pruebas/desarrollo) o PostgreSQL/Supabase (producción).

Si existe la variable DATABASE_URL y el servicio no recibe una ruta explícita, todos los
microservicios guardan en esa base PostgreSQL (cada uno en sus propias tablas). Si no,
cada servicio usa su archivo SQLite. El resto del código usa siempre `?` como marcador.
"""
import os
import re
import sqlite3
import threading
import weakref
from datetime import datetime, timezone

try:  # psycopg solo es necesario cuando se usa PostgreSQL
    import psycopg
    from psycopg.rows import dict_row
    IntegrityError = (sqlite3.IntegrityError, psycopg.errors.IntegrityError)
except ImportError:  # pragma: no cover
    psycopg = None
    IntegrityError = (sqlite3.IntegrityError,)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_path(service: str) -> str:
    return os.path.join(os.getenv("DATA_DIR", "data"), f"{service}.db")


def database_url() -> str | None:
    return os.getenv("DATABASE_URL") or None


def to_postgres(sql: str) -> str:
    sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    return sql.replace("?", "%s")


class Db:
    instances: "weakref.WeakSet[Db]" = weakref.WeakSet()

    def __init__(self, path: str | None, schema: str, service: str = ""):
        self.lock = threading.Lock()
        Db.instances.add(self)
        self.pg_url = database_url() if path is None else None
        self.conn = None
        if self.pg_url and psycopg is None:
            self.pg_url = None
        if self.pg_url:
            try:
                with self.lock:
                    self._pg()
            except psycopg.OperationalError as e:  # sin base: seguir en SQLite en vez de caer
                print(f"[DB_FALLBACK] No se pudo conectar a PostgreSQL ({service}): {e}", flush=True)
                self.pg_url = None
        if self.pg_url:
            with self.lock:
                for stmt in [s for s in to_postgres(schema).split(";") if s.strip()]:
                    try:  # las tablas ya existen en Supabase: si el rol no es dueño, se ignora
                        self.conn.execute(stmt)
                        self.conn.commit()
                    except psycopg.errors.InsufficientPrivilege:
                        self.conn.rollback()
            return
        path = path or default_path(service)
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.executescript(schema)
            self.conn.commit()

    @property
    def kind(self) -> str:
        return "postgres" if self.pg_url else "sqlite"

    # ---- PostgreSQL ----
    def _pg(self):
        if self.conn is None or self.conn.closed:
            # prepare_threshold=None: compatible con el pooler de Supabase (modo transacción)
            self.conn = psycopg.connect(self.pg_url, row_factory=dict_row, prepare_threshold=None,
                                        connect_timeout=10)
        return self.conn

    def _run(self, sql: str, params: tuple, fetch: str | None):
        """Ejecuta una sentencia; en PostgreSQL reconecta una vez si la conexión se cayó."""
        if not self.pg_url:
            cur = self.conn.execute(sql, params)
            if fetch == "one":
                row = cur.fetchone()
                return dict(row) if row else None
            if fetch == "all":
                return [dict(r) for r in cur.fetchall()]
            self.conn.commit()
            return cur.lastrowid
        sql = to_postgres(sql)
        insert = fetch is None and re.match(r"\s*INSERT", sql, re.I) is not None
        if insert:
            sql += " RETURNING id"
        for attempt in (1, 2):
            try:
                conn = self._pg()
                cur = conn.execute(sql, params)
                if fetch == "one":
                    out = cur.fetchone()
                elif fetch == "all":
                    out = cur.fetchall()
                elif insert:
                    out = cur.fetchone()["id"]
                else:
                    out = None
                conn.commit()
                return out
            except psycopg.OperationalError:
                self.conn = None
                if attempt == 2:
                    raise
            except Exception:
                self.conn.rollback()
                raise

    def execute(self, sql: str, params: tuple = ()) -> int:
        with self.lock:
            return self._run(sql, params, None)

    def one(self, sql: str, params: tuple = ()):
        with self.lock:
            return self._run(sql, params, "one")

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.lock:
            return self._run(sql, params, "all")

    def close(self):
        with self.lock:
            if self.conn is not None:
                self.conn.close()
                self.conn = None


def close_all() -> None:
    for db in list(Db.instances):
        db.close()
