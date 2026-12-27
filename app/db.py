"""SQLite storage: schema, connection helper and seeding from the dataset."""
import json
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
CREATE TABLE IF NOT EXISTS order_events (
    order_id TEXT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    status   TEXT NOT NULL,
    at       REAL NOT NULL,
    PRIMARY KEY (order_id, status)
);
"""

_lock = threading.RLock()
_initialised: set[str] = set()


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


@contextmanager
def tx():
    """One serialised transaction. SQLite is single-writer, so a process lock keeps
    read-modify-write sequences (cart edits, confirmation use) atomic."""
    with _lock:
        con = _connect()
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def init_db() -> None:
    with _lock:
        if config.DB_PATH in _initialised:
            return
        con = _connect()
        try:
            con.execute("PRAGMA journal_mode = WAL")
            con.executescript(SCHEMA)
            if con.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0] == 0:
                _seed(con)
            con.commit()
        finally:
            con.close()
        _initialised.add(config.DB_PATH)


def _seed(con: sqlite3.Connection) -> None:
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
