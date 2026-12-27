"""Storage: schema, connection helper and seeding from the dataset.

SQLite by default. When DATABASE_URL is set, the same SQL runs on Postgres through a small
adapter (placeholders, INSERT OR IGNORE, literal % signs, REAL timestamps as double precision),
so the rest of the code is written once.
"""
import json
import re
import sqlite3
import threading
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    email         TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
    user_id   TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    address   TEXT NOT NULL DEFAULT '',
    city      TEXT NOT NULL,
    lat       REAL NOT NULL,
    lng       REAL NOT NULL,
    diet      TEXT NOT NULL CHECK (diet IN ('veg','jain','eggetarian','nonveg')),
    allergens TEXT NOT NULL DEFAULT '[]',
    budget    INTEGER NOT NULL DEFAULT 500
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS restaurants (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    city        TEXT NOT NULL,
    cuisine     TEXT NOT NULL,
    description TEXT NOT NULL,
    lat         REAL NOT NULL,
    lng         REAL NOT NULL,
    rating      REAL NOT NULL,
    open_hours  TEXT NOT NULL,
    is_open     INTEGER NOT NULL,
    price_band  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rest_city ON restaurants(city);
CREATE TABLE IF NOT EXISTS dishes (
    id            TEXT PRIMARY KEY,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    name          TEXT NOT NULL,
    veg_type      TEXT NOT NULL CHECK (veg_type IN ('veg','egg','nonveg')),
    jain_friendly INTEGER NOT NULL,
    spice_level   INTEGER NOT NULL,
    allergens     TEXT NOT NULL,
    price         INTEGER NOT NULL,
    prep_minutes  INTEGER NOT NULL,
    rating        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dish_rest ON dishes(restaurant_id);
CREATE TABLE IF NOT EXISTS carts (
    user_id       TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id TEXT,
    updated_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cart_items (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    dish_id TEXT NOT NULL REFERENCES dishes(id),
    qty     INTEGER NOT NULL CHECK (qty > 0),
    PRIMARY KEY (user_id, dish_id)
);
CREATE TABLE IF NOT EXISTS confirmations (
    id                TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cart_fingerprint  TEXT NOT NULL,
    total             INTEGER NOT NULL,
    needs_amount_ack  INTEGER NOT NULL,
    created_at        REAL NOT NULL,
    expires_at        REAL NOT NULL,
    used_at           REAL
);
CREATE TABLE IF NOT EXISTS orders (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    items         TEXT NOT NULL,
    subtotal      INTEGER NOT NULL,
    delivery_fee  INTEGER NOT NULL,
    total         INTEGER NOT NULL,
    eta_minutes   INTEGER NOT NULL,
    address       TEXT NOT NULL,
    status        TEXT NOT NULL,
    stage_seconds REAL NOT NULL,
    placed_at     REAL NOT NULL,
    cancelled_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE TABLE IF NOT EXISTS order_idempotency (
    user_id   TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key       TEXT NOT NULL,
    order_id  TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS group_orders (
    code          TEXT PRIMARY KEY,
    host_user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id),
    status        TEXT NOT NULL,
    created_at    REAL NOT NULL,
    expires_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS group_items (
    code    TEXT NOT NULL REFERENCES group_orders(code) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    dish_id TEXT NOT NULL REFERENCES dishes(id),
    qty     INTEGER NOT NULL CHECK (qty > 0),
    PRIMARY KEY (code, user_id, dish_id)
);
CREATE TABLE IF NOT EXISTS order_events (
    order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    status   TEXT NOT NULL,
    at       REAL NOT NULL,
    PRIMARY KEY (order_id, status)
);
"""

_lock = threading.RLock()
_initialised: set[str] = set()


# --- Postgres adapter ----------------------------------------------------------------

class _PgRow(dict):
    """A row usable like sqlite3.Row: by column name or by position."""
    __slots__ = ("_vals",)

    def __init__(self, cols, vals):
        super().__init__(zip(cols, vals))
        self._vals = vals

    def __getitem__(self, k):
        return self._vals[k] if isinstance(k, int) else dict.__getitem__(self, k)


def _pg_sql(sql: str) -> str:
    sql = re.sub(r"\bINSERT OR IGNORE INTO\b(.*)$", r"INSERT INTO\1 ON CONFLICT DO NOTHING", sql,
                 flags=re.S | re.I)
    sql = sql.replace("%", "%%")
    sql = re.sub(r":([a-z_]+)\b", r"%(\1)s", sql)
    return sql.replace("?", "%s")


class _PgConn:
    def __init__(self, raw):
        self.raw = raw

    def _cur(self):
        def factory(cursor):
            cols = [d.name for d in cursor.description] if cursor.description else []
            return lambda vals: _PgRow(cols, vals)
        return self.raw.cursor(row_factory=factory)

    def execute(self, sql, params=()):
        cur = self._cur()
        cur.execute(_pg_sql(sql), params if params else None)
        return cur

    def executemany(self, sql, seq):
        cur = self._cur()
        cur.executemany(_pg_sql(sql), list(seq))
        return cur

    def executescript(self, script):
        script = re.sub(r"\bREAL\b", "DOUBLE PRECISION", script)
        with self.raw.cursor() as cur:
            cur.execute(script)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        pass  # one long-lived connection, reused under the process lock


_pg: _PgConn | None = None


def _pg_connect() -> _PgConn:
    global _pg
    import psycopg  # only needed when DATABASE_URL is set
    if _pg is None or _pg.raw.closed or _pg.raw.broken:
        # prepare_threshold=None: no server-side prepared statements, so it also works
        # behind Neon's connection pooler (PgBouncer in transaction mode).
        _pg = _PgConn(psycopg.connect(config.DATABASE_URL, connect_timeout=15,
                                      prepare_threshold=None))
    return _pg


def _connect():
    if config.DATABASE_URL:
        return _pg_connect()
    con = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def backend() -> str:
    return "postgres" if config.DATABASE_URL else "sqlite"


_local = threading.local()


@contextmanager
def tx():
    """One serialised transaction. A process lock keeps read-modify-write sequences
    (cart edits, confirmation use) atomic on both backends. A nested tx() joins the outer
    transaction, so a helper can never commit half of its caller's work."""
    outer = getattr(_local, "con", None)
    if outer is not None:
        yield outer
        return
    with _lock:
        con = _connect()
        _local.con = con
        try:
            yield con
            con.commit()
        except Exception:
            try:
                con.rollback()
            except Exception:  # noqa: BLE001  a dropped Postgres connection is replaced next time
                pass
            raise
        finally:
            _local.con = None
            con.close()


def _migrate(con) -> None:
    """Additive, idempotent schema changes for databases created by older versions."""
    if config.DATABASE_URL:
        con.execute("ALTER TABLE cart_items ADD COLUMN IF NOT EXISTS for_users TEXT")
    else:
        cols = [r[1] for r in con.execute("PRAGMA table_info(cart_items)").fetchall()]
        if "for_users" not in cols:
            con.execute("ALTER TABLE cart_items ADD COLUMN for_users TEXT")


def init_db() -> None:
    key = config.DATABASE_URL or config.DB_PATH
    with _lock:
        if key in _initialised:
            return
        con = _connect()
        try:
            if not config.DATABASE_URL:
                con.execute("PRAGMA journal_mode = WAL")
            con.executescript(SCHEMA)
            _migrate(con)
            if con.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0:
                _seed(con)
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
        _initialised.add(key)


def _seed(con) -> None:
    restaurants = json.loads((config.DATA_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((config.DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
    con.executemany(
        "INSERT INTO restaurants VALUES (:id,:name,:city,:cuisine,:description,:lat,:lng,"
        ":rating,:open_hours,:is_open,:price_band)",
        [{**r, "is_open": int(bool(r["is_open"]))} for r in restaurants],
    )
    con.executemany(
        "INSERT INTO dishes VALUES (:id,:restaurant_id,:name,:veg_type,:jain_friendly,"
        ":spice_level,:allergens,:price,:prep_minutes,:rating)",
        [{**d, "jain_friendly": int(bool(d["jain_friendly"])),
          "allergens": json.dumps(d["allergens"])} for d in dishes],
    )
