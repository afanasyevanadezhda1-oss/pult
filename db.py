"""База проекта «Пульт»: схема и доступ.

Одно правило — в одном месте: все таблицы описаны здесь, все загрузчики
пишут через эти функции.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from config import DB_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;

-- Выкупы WB по дням (источник: nm-report, buyoutsCount)
CREATE TABLE IF NOT EXISTS wb_sales (
    nm_id      TEXT NOT NULL,
    article    TEXT NOT NULL,
    day        TEXT NOT NULL,        -- YYYY-MM-DD
    month      TEXT NOT NULL,        -- YYYY-MM
    qty        INTEGER NOT NULL,
    revenue    REAL NOT NULL,
    PRIMARY KEY (nm_id, day)
);
CREATE INDEX IF NOT EXISTS ix_wb_sales_month ON wb_sales(month);
CREATE INDEX IF NOT EXISTS ix_wb_sales_article ON wb_sales(article);

-- Возвраты WB (факт, только 90 дней)
CREATE TABLE IF NOT EXISTS wb_returns (
    sale_id    TEXT PRIMARY KEY,
    nm_id      TEXT,
    article    TEXT,
    day        TEXT,
    price      REAL
);

-- Продажи Ozon по SKU и месяцам
CREATE TABLE IF NOT EXISTS ozon_sales (
    offer_id   TEXT NOT NULL,
    month      TEXT NOT NULL,
    qty_sold   INTEGER NOT NULL DEFAULT 0,
    qty_return INTEGER NOT NULL DEFAULT 0,
    revenue    REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (offer_id, month)
);
CREATE INDEX IF NOT EXISTS ix_ozon_month ON ozon_sales(month);

-- Состояние месяцев Ozon: сколько строк пришло и сколько уникальных
CREATE TABLE IF NOT EXISTS ozon_months (
    month       TEXT PRIMARY KEY,
    rows_total  INTEGER NOT NULL,
    rows_unique INTEGER NOT NULL,
    status      TEXT NOT NULL,       -- ok | bad
    note        TEXT,
    updated     TEXT
);

-- Остатки WB по складам (снимок на дату)
CREATE TABLE IF NOT EXISTS stocks_wb (
    snapshot   TEXT NOT NULL,
    sku        TEXT NOT NULL,
    article    TEXT NOT NULL,
    size       TEXT,
    warehouse  TEXT NOT NULL,
    qty        INTEGER NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'wb',   -- wb (склад WB) | seller (свой)
    PRIMARY KEY (snapshot, sku, warehouse)
);

-- Остатки Ozon по складам (склады маркетплейса и свои — в kind)
CREATE TABLE IF NOT EXISTS stocks_ozon (
    snapshot   TEXT NOT NULL,
    sku        TEXT NOT NULL,
    article    TEXT NOT NULL,
    size       TEXT,
    warehouse  TEXT NOT NULL,
    qty        INTEGER NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'fbo',  -- fbo (Ozon) | fbs (свой)
    PRIMARY KEY (snapshot, sku, warehouse)
);

-- Остатки МойСклада (снимок на дату)
CREATE TABLE IF NOT EXISTS stocks_ms (
    snapshot   TEXT NOT NULL,
    sku        TEXT NOT NULL,
    warehouse  TEXT NOT NULL,
    qty        REAL NOT NULL,
    PRIMARY KEY (snapshot, sku, warehouse)
);

-- Размерная сетка WB (за окно 90 дней)
CREATE TABLE IF NOT EXISTS wb_sizes (
    period_end TEXT NOT NULL,
    article    TEXT NOT NULL,
    size       TEXT NOT NULL,
    qty        INTEGER NOT NULL,
    PRIMARY KEY (period_end, article, size)
);

-- Штрафы и удержания WB
CREATE TABLE IF NOT EXISTS penalties (
    id        TEXT PRIMARY KEY,       -- тип|дата|nmId|сумма (стабильный ключ)
    kind      TEXT NOT NULL,          -- габариты | подмены | нет маркировки | финансы
    day       TEXT,
    nm_id     TEXT,
    article   TEXT,                   -- артикул продавца, если известен
    relates   TEXT,                   -- FBW | FBS | не указано
    supply    TEXT,                   -- номер поставки / incomeId
    srid      TEXT,                   -- srid заказа, если есть
    amount    REAL NOT NULL DEFAULT 0,
    reversal  REAL NOT NULL DEFAULT 0,
    due       REAL NOT NULL DEFAULT 0,   -- amount - reversal
    subject   TEXT,
    details   TEXT
);
CREATE INDEX IF NOT EXISTS ix_pen_day ON penalties(day);
CREATE INDEX IF NOT EXISTS ix_pen_kind ON penalties(kind);

-- Заказы FBS (WB и Ozon) — снимок на момент выгрузки
CREATE TABLE IF NOT EXISTS orders (
    marketplace TEXT NOT NULL,        -- Wildberries | Ozon
    order_id    TEXT NOT NULL,        -- WB: id задания; Ozon: posting_number
    srid        TEXT,
    status      TEXT,                 -- статус площадки
    status_ru   TEXT,
    warehouse   TEXT,
    article     TEXT,
    qty         INTEGER DEFAULT 1,
    barcode     TEXT,
    supply      TEXT,
    created_at  TEXT,                 -- ISO, UTC
    deadline_at TEXT,                 -- ISO, UTC: срок отгрузки
    deadline_src TEXT,                -- откуда взят срок
    snapshot    TEXT NOT NULL,        -- дата выгрузки
    PRIMARY KEY (marketplace, order_id, snapshot)
);
CREATE INDEX IF NOT EXISTS ix_orders_snap ON orders(snapshot);
CREATE INDEX IF NOT EXISTS ix_orders_article ON orders(article);

-- Все заказы (WB и Ozon) за период — снимок на момент выгрузки, без
-- фильтрации по статусу: здесь и отправленные, и отменённые, и брак.
-- Отличие от orders: там только то, что ещё «висит» на сборке, со сроком отгрузки.
CREATE TABLE IF NOT EXISTS orders_all (
    marketplace TEXT NOT NULL,        -- Wildberries | Ozon
    order_id    TEXT NOT NULL,        -- ключ строки: у WB номер сборочного задания,
                                      -- у Ozon posting_number (с суффиксом товара,
                                      -- если в отправлении несколько позиций)
    order_num   TEXT,                 -- номер заказа (srid / order_number)
    article     TEXT,
    wb_article  TEXT,                 -- артикул WB (nmId) / sku Ozon
    barcode     TEXT,
    status      TEXT,
    warehouse   TEXT,                 -- склад продавца (откуда собираем)
    city        TEXT,                 -- город склада
    ship_point  TEXT,                 -- пункт отгрузки
    diff_city   TEXT,                 -- города склада и пункта разные
    sticker     TEXT,
    supply      TEXT,                 -- номер поставки
    task_id     TEXT,                 -- номер сборочного задания (как показываем)
    created_at  TEXT,                 -- дата заказа, ISO (время московское)
    qty         INTEGER DEFAULT 1,
    wb_penalty  REAL DEFAULT 0,       -- штраф WB по этому заказу, ₽
    penalty_reason TEXT,
    ozon_penalty REAL DEFAULT 0,      -- штраф Ozon по этому заказу, ₽
    snapshot    TEXT NOT NULL,        -- дата выгрузки
    PRIMARY KEY (marketplace, order_id, snapshot)
);
CREATE INDEX IF NOT EXISTS ix_oall_snap ON orders_all(snapshot);
CREATE INDEX IF NOT EXISTS ix_oall_article ON orders_all(article);
CREATE INDEX IF NOT EXISTS ix_oall_created ON orders_all(created_at);

-- Журнал загрузок: что и когда получено
CREATE TABLE IF NOT EXISTS load_log (
    source  TEXT NOT NULL,
    key     TEXT NOT NULL,
    rows    INTEGER,
    status  TEXT NOT NULL,           -- ok | bad | error
    note    TEXT,
    updated TEXT NOT NULL,
    PRIMARY KEY (source, key)
);

-- Настройки, которые задаёт владелец: цена ткани, метраж, сроки поставки.
-- Хранятся в базе, чтобы не вводить заново при каждом запуске.
CREATE TABLE IF NOT EXISTS settings (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL,
    updated TEXT NOT NULL
);
"""


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn) -> None:
    """Дописать колонки в старую базу. CREATE TABLE IF NOT EXISTS их не добавит."""
    for table in ("stocks_wb", "stocks_ozon"):
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if cols and "kind" not in cols:
            default = "wb" if table == "stocks_wb" else "fbo"
            conn.execute(f"ALTER TABLE {table} ADD COLUMN kind TEXT "
                         f"NOT NULL DEFAULT '{default}'")
            conn.commit()


def log(conn, source: str, key: str, rows: int, status: str,
        note: str = "") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO load_log(source,key,rows,status,note,updated)"
        " VALUES (?,?,?,?,?,?)",
        (source, key, rows, status, note,
         datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def last_load(conn, source: str, key: str):
    return conn.execute(
        "SELECT * FROM load_log WHERE source=? AND key=?",
        (source, key)).fetchone()


def upsert_wb_sales(conn, rows) -> int:
    """rows: (nm_id, article, day, month, qty, revenue)."""
    conn.executemany(
        "INSERT OR REPLACE INTO wb_sales(nm_id,article,day,month,qty,revenue)"
        " VALUES (?,?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def upsert_ozon_sales(conn, rows) -> int:
    conn.executemany(
        "INSERT OR REPLACE INTO ozon_sales"
        "(offer_id,month,qty_sold,qty_return,revenue) VALUES (?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def replace_sizes(conn, period_end: str, rows) -> int:
    conn.execute("DELETE FROM wb_sizes WHERE period_end=?", (period_end,))
    conn.executemany(
        "INSERT OR REPLACE INTO wb_sizes(period_end,article,size,qty)"
        " VALUES (?,?,?,?)", [(period_end, a, s, q) for a, s, q in rows])
    conn.commit()
    return len(rows)


def replace_stocks_wb(conn, snapshot: str, rows) -> int:
    """rows: (sku, article, size, warehouse, qty, kind)."""
    conn.execute("DELETE FROM stocks_wb WHERE snapshot=?", (snapshot,))
    conn.executemany(
        "INSERT OR REPLACE INTO stocks_wb"
        "(snapshot,sku,article,size,warehouse,qty,kind) VALUES (?,?,?,?,?,?,?)",
        [(snapshot, sku, art, size, wh, q, kind)
         for sku, art, size, wh, q, kind in rows])
    conn.commit()
    return len(rows)


def replace_stocks_ozon(conn, snapshot: str, rows) -> int:
    """rows: (sku, article, size, warehouse, qty, kind)."""
    conn.execute("DELETE FROM stocks_ozon WHERE snapshot=?", (snapshot,))
    conn.executemany(
        "INSERT OR REPLACE INTO stocks_ozon"
        "(snapshot,sku,article,size,warehouse,qty,kind) VALUES (?,?,?,?,?,?,?)",
        [(snapshot, sku, art, size, wh, q, kind)
         for sku, art, size, wh, q, kind in rows])
    conn.commit()
    return len(rows)


def replace_stocks_ms(conn, snapshot: str, rows) -> int:
    conn.execute("DELETE FROM stocks_ms WHERE snapshot=?", (snapshot,))
    conn.executemany(
        "INSERT OR REPLACE INTO stocks_ms(snapshot,sku,warehouse,qty)"
        " VALUES (?,?,?,?)", [(snapshot, sku, wh, q) for sku, wh, q in rows])
    conn.commit()
    return len(rows)


def replace_penalties(conn, rows) -> int:
    """rows: (id, kind, day, nm_id, article, relates, supply, srid,
            amount, reversal, due, subject, details)."""
    conn.executemany(
        "INSERT OR REPLACE INTO penalties(id,kind,day,nm_id,article,relates,"
        "supply,srid,amount,reversal,due,subject,details) VALUES (?,?,?,?,?,"
        "?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def replace_orders(conn, snapshot: str, rows) -> int:
    """rows: (marketplace, order_id, srid, status, status_ru, warehouse,
            article, qty, barcode, supply, created_at, deadline_at,
            deadline_src)."""
    conn.execute("DELETE FROM orders WHERE snapshot=?", (snapshot,))
    conn.executemany(
        "INSERT OR REPLACE INTO orders(marketplace,order_id,srid,status,"
        "status_ru,warehouse,article,qty,barcode,supply,created_at,"
        "deadline_at,deadline_src,snapshot) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [tuple(r) + (snapshot,) for r in rows])
    conn.commit()
    return len(rows)


def replace_orders_all(conn, snapshot: str, rows) -> int:
    """Все заказы одним снимком.

    rows: (marketplace, order_id, order_num, article, wb_article, barcode,
           status, warehouse, city, ship_point, diff_city, sticker, supply,
           task_id, created_at, qty, wb_penalty, penalty_reason, ozon_penalty).

    Храним только последний снимок: таблица большая (~12 тыс. строк), а
    история статусов отдельной ценности не имеет — база не должна расти
    на несколько мегабайт каждый день.
    """
    conn.execute("DELETE FROM orders_all WHERE snapshot <> ?", (snapshot,))
    conn.executemany(
        "INSERT OR REPLACE INTO orders_all(marketplace,order_id,order_num,"
        "article,wb_article,barcode,status,warehouse,city,ship_point,diff_city,"
        "sticker,supply,task_id,created_at,qty,wb_penalty,penalty_reason,"
        "ozon_penalty,snapshot) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [tuple(r) + (snapshot,) for r in rows])
    conn.commit()
    return len(rows)


def latest(conn, table: str, column: str = "snapshot") -> str | None:
    row = conn.execute(f"SELECT MAX({column}) AS m FROM {table}").fetchone()
    return row["m"] if row and row["m"] else None


def get_setting(conn, key: str, default=None):
    """Настройка владельца или default, если не задана."""
    row = conn.execute("SELECT value FROM settings WHERE key=?",
                       (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key: str, value) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings(key,value,updated) VALUES (?,?,?)",
        (key, str(value), datetime.now().isoformat(timespec="seconds")))
    conn.commit()


def settings_dump(conn) -> dict:
    return {r["key"]: r["value"] for r in
            conn.execute("SELECT key,value FROM settings ORDER BY key")}
