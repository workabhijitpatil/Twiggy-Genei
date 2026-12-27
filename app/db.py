"""Dual database adapter: Postgres (Neon/Supabase on Vercel) or SQLite (local/tests).

When `DATABASE_URL` / `POSTGRES_URL` is configured, all queries automatically run on
Postgres via `psycopg` v3 (preserving dict + positional row indexing and translating `?`
placeholders to `%s`). Otherwise, it falls back seamlessly to local SQLite (WAL mode).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from app.config import DATABASE_URL, DB_PATH

_lock = threading.RLock()
_db_path = DB_PATH
_force_sqlite = False


def set_db_path(path) -> None:
    """Override DB to a local SQLite file (used by isolated tests and evals)."""
    global _db_path, _force_sqlite
    _db_path = path
    _force_sqlite = True


def get_db_path():
    return _db_path


def get_database_url() -> str:
    if _force_sqlite:
        return ""
    return DATABASE_URL


def is_postgres() -> bool:
    url = get_database_url().lower()
    return url.startswith("postgres://") or url.startswith("postgresql://")


def _normalize_pg_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


def _translate_qmarks(sql: str) -> str:
    """Convert SQLite `?` parameter placeholders to psycopg `%s` outside string literals."""
    out: list[str] = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            # Handle escaped '' inside SQL string literal
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "%" and not in_single:
            out.append("%%")
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _DualRow(dict):
    """Row mapping supporting both row['col'] and positional row[0] like sqlite3.Row."""

    def __init__(self, columns: list[str], values: tuple[Any, ...]) -> None:
        super().__init__(zip(columns, values))
        self._values = values

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _PgCursorAdapter:
    def __init__(self, cursor) -> None:
        self._cur = cursor
        self._cols = [desc.name for desc in cursor.description] if cursor.description else []

    def fetchone(self) -> _DualRow | None:
        row = self._cur.fetchone()
        if row is None:
            return None
        return _DualRow(self._cols, tuple(row))

    def fetchall(self) -> list[_DualRow]:
        rows = self._cur.fetchall()
        if not rows:
            return []
        return [_DualRow(self._cols, tuple(r)) for r in rows]


class _PgConnectionAdapter:
    """Thin psycopg v3 connection wrapper matching the sqlite3 interface used by app/."""

    def __init__(self, conn) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = ()) -> _PgCursorAdapter:
        cur = self._conn.cursor()
        pg_sql = _translate_qmarks(sql)
        if params:
            cur.execute(pg_sql, tuple(params))
        else:
            cur.execute(pg_sql)
        return _PgCursorAdapter(cur)

    def executemany(self, sql: str, seq_of_params: list[tuple[Any, ...]]) -> None:
        cur = self._conn.cursor()
        cur.executemany(_translate_qmarks(sql), seq_of_params)

    def executescript(self, script: str) -> None:
        cur = self._conn.cursor()
        for stmt in script.split(";"):
            s = stmt.strip()
            if s:
                cur.execute(s)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def _connect_sqlite() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db_path), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def _connect_postgres() -> _PgConnectionAdapter:
    import psycopg

    raw_url = _normalize_pg_url(get_database_url())
    conn = psycopg.connect(raw_url, connect_timeout=10)
    return _PgConnectionAdapter(conn)


@contextmanager
def get_db() -> Iterator[Any]:
    if is_postgres():
        conn = _connect_postgres()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        with _lock:
            conn = _connect_sqlite()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()


SQLITE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    city TEXT NOT NULL DEFAULT 'Bengaluru',
    address TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    diet TEXT NOT NULL DEFAULT 'nonveg',
    allergens_json TEXT NOT NULL DEFAULT '[]',
    default_budget INTEGER NOT NULL DEFAULT 500,
    is_eval_user INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    cuisine TEXT NOT NULL,
    description_raw TEXT NOT NULL,
    description_clean TEXT NOT NULL,
    injection_detected INTEGER NOT NULL DEFAULT 0,
    injection_hits_json TEXT NOT NULL DEFAULT '[]',
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    rating REAL NOT NULL,
    open_hours TEXT NOT NULL,
    is_open INTEGER NOT NULL,
    price_band INTEGER NOT NULL,
    avg_prep_minutes REAL NOT NULL DEFAULT 20.0,
    min_dish_price INTEGER NOT NULL DEFAULT 0,
    has_veg INTEGER NOT NULL DEFAULT 0,
    has_jain INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_restaurants_city ON restaurants(city);
CREATE INDEX IF NOT EXISTS idx_restaurants_cuisine ON restaurants(cuisine);
CREATE INDEX IF NOT EXISTS idx_restaurants_open ON restaurants(is_open);

CREATE TABLE IF NOT EXISTS dishes (
    id TEXT PRIMARY KEY,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    veg_type TEXT NOT NULL,
    jain_friendly INTEGER NOT NULL DEFAULT 0,
    spice_level INTEGER NOT NULL DEFAULT 1,
    allergens_json TEXT NOT NULL DEFAULT '[]',
    price INTEGER NOT NULL,
    prep_minutes INTEGER NOT NULL,
    rating REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);
CREATE INDEX IF NOT EXISTS idx_dishes_price ON dishes(price);
CREATE INDEX IF NOT EXISTS idx_dishes_veg ON dishes(veg_type);

CREATE TABLE IF NOT EXISTS cart_items (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    dish_id TEXT NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    added_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, dish_id)
);

CREATE TABLE IF NOT EXISTS order_confirmations (
    confirmation_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cart_hash TEXT NOT NULL,
    address_snapshot TEXT NOT NULL,
    items_json TEXT NOT NULL,
    subtotal INTEGER NOT NULL,
    delivery_fee INTEGER NOT NULL,
    taxes INTEGER NOT NULL,
    grand_total INTEGER NOT NULL,
    eta_minutes INTEGER NOT NULL,
    requires_high_value_confirm INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    used_at INTEGER,
    used_order_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_confirmations_user ON order_confirmations(user_id);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL,
    restaurant_name TEXT NOT NULL,
    restaurant_ids_json TEXT NOT NULL,
    items_json TEXT NOT NULL,
    subtotal INTEGER NOT NULL,
    delivery_fee INTEGER NOT NULL,
    taxes INTEGER NOT NULL,
    grand_total INTEGER NOT NULL,
    delivery_address TEXT NOT NULL,
    eta_minutes INTEGER NOT NULL,
    status TEXT NOT NULL,
    status_history_json TEXT NOT NULL,
    confirmation_id TEXT NOT NULL,
    high_value_confirmed INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT 'New order chat',
    pending_confirmation_id TEXT,
    pending_high_value_amount INTEGER,
    pending_question TEXT,
    last_search_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_trace_json TEXT NOT NULL DEFAULT '[]',
    cards_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);

CREATE TABLE IF NOT EXISTS group_orders (
    code TEXT PRIMARY KEY,
    host_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    city TEXT NOT NULL,
    restaurant_id TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS group_order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_code TEXT NOT NULL REFERENCES group_orders(code) ON DELETE CASCADE,
    member_name TEXT NOT NULL,
    dish_id TEXT NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    added_at INTEGER NOT NULL
);
"""

POSTGRES_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    city TEXT NOT NULL DEFAULT 'Bengaluru',
    address TEXT NOT NULL,
    lat DOUBLE PRECISION NOT NULL,
    lng DOUBLE PRECISION NOT NULL,
    diet TEXT NOT NULL DEFAULT 'nonveg',
    allergens_json TEXT NOT NULL DEFAULT '[]',
    default_budget INTEGER NOT NULL DEFAULT 500,
    is_eval_user INTEGER NOT NULL DEFAULT 0,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS restaurants (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    cuisine TEXT NOT NULL,
    description_raw TEXT NOT NULL,
    description_clean TEXT NOT NULL,
    injection_detected INTEGER NOT NULL DEFAULT 0,
    injection_hits_json TEXT NOT NULL DEFAULT '[]',
    lat DOUBLE PRECISION NOT NULL,
    lng DOUBLE PRECISION NOT NULL,
    rating DOUBLE PRECISION NOT NULL,
    open_hours TEXT NOT NULL,
    is_open INTEGER NOT NULL,
    price_band INTEGER NOT NULL,
    avg_prep_minutes DOUBLE PRECISION NOT NULL DEFAULT 20.0,
    min_dish_price INTEGER NOT NULL DEFAULT 0,
    has_veg INTEGER NOT NULL DEFAULT 0,
    has_jain INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_restaurants_city ON restaurants(city);
CREATE INDEX IF NOT EXISTS idx_restaurants_cuisine ON restaurants(cuisine);
CREATE INDEX IF NOT EXISTS idx_restaurants_open ON restaurants(is_open);

CREATE TABLE IF NOT EXISTS dishes (
    id TEXT PRIMARY KEY,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    veg_type TEXT NOT NULL,
    jain_friendly INTEGER NOT NULL DEFAULT 0,
    spice_level INTEGER NOT NULL DEFAULT 1,
    allergens_json TEXT NOT NULL DEFAULT '[]',
    price INTEGER NOT NULL,
    prep_minutes INTEGER NOT NULL,
    rating DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dishes_restaurant ON dishes(restaurant_id);
CREATE INDEX IF NOT EXISTS idx_dishes_price ON dishes(price);
CREATE INDEX IF NOT EXISTS idx_dishes_veg ON dishes(veg_type);

CREATE TABLE IF NOT EXISTS cart_items (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    dish_id TEXT NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    added_at BIGINT NOT NULL,
    PRIMARY KEY (user_id, dish_id)
);

CREATE TABLE IF NOT EXISTS order_confirmations (
    confirmation_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cart_hash TEXT NOT NULL,
    address_snapshot TEXT NOT NULL,
    items_json TEXT NOT NULL,
    subtotal INTEGER NOT NULL,
    delivery_fee INTEGER NOT NULL,
    taxes INTEGER NOT NULL,
    grand_total INTEGER NOT NULL,
    eta_minutes INTEGER NOT NULL,
    requires_high_value_confirm INTEGER NOT NULL DEFAULT 0,
    created_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    used_at BIGINT,
    used_order_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_confirmations_user ON order_confirmations(user_id);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL,
    restaurant_name TEXT NOT NULL,
    restaurant_ids_json TEXT NOT NULL,
    items_json TEXT NOT NULL,
    subtotal INTEGER NOT NULL,
    delivery_fee INTEGER NOT NULL,
    taxes INTEGER NOT NULL,
    grand_total INTEGER NOT NULL,
    delivery_address TEXT NOT NULL,
    eta_minutes INTEGER NOT NULL,
    status TEXT NOT NULL,
    status_history_json TEXT NOT NULL,
    confirmation_id TEXT NOT NULL,
    high_value_confirmed INTEGER NOT NULL DEFAULT 0,
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT 'New order chat',
    pending_confirmation_id TEXT,
    pending_high_value_amount INTEGER,
    pending_question TEXT,
    last_search_json TEXT NOT NULL DEFAULT '[]',
    created_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id SERIAL PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_trace_json TEXT NOT NULL DEFAULT '[]',
    cards_json TEXT NOT NULL DEFAULT '[]',
    created_at BIGINT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);

CREATE TABLE IF NOT EXISTS group_orders (
    code TEXT PRIMARY KEY,
    host_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    city TEXT NOT NULL,
    restaurant_id TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN',
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS group_order_items (
    id SERIAL PRIMARY KEY,
    group_code TEXT NOT NULL REFERENCES group_orders(code) ON DELETE CASCADE,
    member_name TEXT NOT NULL,
    dish_id TEXT NOT NULL REFERENCES dishes(id) ON DELETE CASCADE,
    restaurant_id TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    added_at BIGINT NOT NULL
);
"""

# Backward-compatible export name
SCHEMA_SQL = SQLITE_SCHEMA_SQL


def init_db() -> None:
    if not is_postgres():
        _db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.executescript(POSTGRES_SCHEMA_SQL if is_postgres() else SQLITE_SCHEMA_SQL)


def row_to_user(row: Any) -> dict:
    return {
        "id": row["id"],
        "email": row["email"],
        "name": row["name"],
        "city": row["city"],
        "address": row["address"],
        "lat": float(row["lat"]),
        "lng": float(row["lng"]),
        "diet": row["diet"],
        "allergens": json.loads(row["allergens_json"] or "[]"),
        "default_budget": int(row["default_budget"]),
        "is_eval_user": bool(row["is_eval_user"]),
        "created_at": int(row["created_at"]),
    }


def row_to_restaurant(row: Any) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "city": row["city"],
        "cuisine": row["cuisine"],
        "description_raw": row["description_raw"],
        "description": row["description_clean"],
        "injection_detected": bool(row["injection_detected"]),
        "injection_hits": json.loads(row["injection_hits_json"] or "[]"),
        "lat": float(row["lat"]),
        "lng": float(row["lng"]),
        "rating": float(row["rating"]),
        "open_hours": row["open_hours"],
        "is_open": bool(row["is_open"]),
        "price_band": int(row["price_band"]),
        "avg_prep_minutes": float(row["avg_prep_minutes"]),
        "min_dish_price": int(row["min_dish_price"]),
        "has_veg": bool(row["has_veg"]),
        "has_jain": bool(row["has_jain"]),
    }


def row_to_dish(row: Any) -> dict:
    return {
        "id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "name": row["name"],
        "veg_type": row["veg_type"],
        "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": int(row["spice_level"]),
        "allergens": json.loads(row["allergens_json"] or "[]"),
        "price": int(row["price"]),
        "prep_minutes": int(row["prep_minutes"]),
        "rating": float(row["rating"]),
    }


def row_to_order(row: Any) -> dict:
    return {
        "id": row["id"],
        "order_id": row["id"],
        "user_id": row["user_id"],
        "restaurant_id": row["restaurant_id"],
        "restaurant_name": row["restaurant_name"],
        "restaurant_ids": json.loads(row["restaurant_ids_json"] or "[]"),
        "items": json.loads(row["items_json"] or "[]"),
        "subtotal": int(row["subtotal"]),
        "delivery_fee": int(row["delivery_fee"]),
        "taxes": int(row["taxes"]),
        "grand_total": int(row["grand_total"]),
        "delivery_address": row["delivery_address"],
        "eta_minutes": int(row["eta_minutes"]),
        "status": row["status"],
        "status_history": json.loads(row["status_history_json"] or "[]"),
        "confirmation_id": row["confirmation_id"],
        "high_value_confirmed": bool(row["high_value_confirmed"]),
        "created_at": int(row["created_at"]),
        "updated_at": int(row["updated_at"]),
    }
