"""Общий слой для страниц приложения «Пульт».

Здесь только загрузка данных из базы и форматирование. Никаких расчётов:
все правила живут в calc.py / alerts.py, чтобы цифра считалась одним способом
в одном месте. Кэш — чтобы не дёргать базу на каждый клик.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

import alerts as alerts_mod
import calc
import db


def num(x, digits=0) -> str:
    """Число с пробелами между разрядами: 1 234 567."""
    if x is None:
        return "—"
    if isinstance(x, float) and digits == 0:
        x = round(x)
    s = f"{x:,.{digits}f}".replace(",", "\u00a0")
    return s.replace(".", ",")


def money(x, digits=0) -> str:
    if x is None:
        return "—"
    return f"{num(x, digits)} ₽"


def pct(x, digits=1) -> str:
    if x is None:
        return "—"
    return f"{num(x * 100, digits)} %"


def dt(value: str | None) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(str(value)).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(value)[:16]


def metrics(items: list) -> None:
    """Карточки показателей, по четыре в ряд с переносом.

    st.container(horizontal=True) не переносит карточки: то, что не влезло
    по ширине, уходит за край. Раскладываем колонками.

    items: [(заголовок, значение)] или [(заголовок, значение, пояснение)]
    """
    for start in range(0, len(items), 4):
        chunk = items[start:start + 4]
        for col, item in zip(st.columns(len(chunk)), chunk):
            with col:
                if len(item) > 2 and item[2]:
                    st.metric(item[0], item[1], border=True, help=item[2])
                else:
                    st.metric(item[0], item[1], border=True)


def no_data(message: str, command: str | None = None) -> None:
    """Данных нет — говорим об этом прямо, а не показываем ноль."""
    st.warning(message)
    if command:
        st.code(command, language="bash")


# ──────────────── загрузка данных (кэш) ────────────────
def _read(fn):
    conn = db.connect()
    try:
        return fn(conn)
    finally:
        conn.close()


@st.cache_data(ttl="5m", show_spinner=False)
def load_alerts() -> list[dict]:
    return _read(lambda c: alerts_mod.collect(c))


@st.cache_data(ttl="5m", show_spinner=False)
def load_sales() -> dict:
    return _read(lambda c: {a: {m: dict(d) for m, d in mm.items()}
                            for a, mm in calc.sales_by_article(c).items()})


@st.cache_data(ttl="5m", show_spinner=False)
def load_months() -> dict:
    def inner(conn):
        return {"present": list(calc.months_present(conn)),
                "full": list(calc.full_months(conn)),
                "completeness": {m: dict(c) for m, c in
                                 calc.month_completeness(conn).items()}}
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_seasonality() -> dict:
    """Обычные dict вместо defaultdict: кэш сериализует результат,
    а defaultdict со своим конструктором не переживает запись."""
    def inner(conn):
        d = calc.seasonality(conn)
        return {"months": list(d.get("months", [])),
                "coef": {k: float(v) for k, v in d.get("coef", {}).items()},
                "avg": float(d.get("avg") or 0),
                "by_article": {a: {m: float(v) for m, v in mm.items()}
                               for a, mm in d.get("by_article", {}).items()}}
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_forecast() -> dict:
    def inner(conn):
        d = calc.forecast(conn)
        return {"horizon": list(d.get("horizon", [])),
                "base_months": list(d.get("base_months", [])),
                "by_article": {
                    a: {"base": float(v["base"]),
                        "months": {m: float(q)
                                   for m, q in v["months"].items()}}
                    for a, v in d.get("by_article", {}).items()}}
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_cover() -> dict:
    """cover_weeks отдаёт dict со значениями None — приводим к обычным типам."""
    def inner(conn):
        return {a: {"stock": d.get("stock"),
                    "wb": int(d.get("wb") or 0),
                    "ozon": int(d.get("ozon") or 0),
                    "per_week": float(d.get("per_week") or 0),
                    "weeks": d.get("weeks"),
                    "no_data": bool(d.get("no_data"))}
                for a, d in calc.cover_weeks(conn).items()}
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_sales_by_size() -> dict:
    """Продажи по размерам. defaultdict в кэш не кладём — только обычные
    dict и list."""
    def inner(conn):
        d = calc.sales_by_size(conn)
        return {"items": {a: {s: {"ozon": int(v["ozon"]), "wb": int(v["wb"])}
                              for s, v in sizes.items()}
                          for a, sizes in d["items"].items()},
                "ozon_months": list(d["ozon_months"]),
                "wb_period": d["wb_period"]}
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_stocks_by_size() -> dict:
    """Остатки по размерам."""
    def inner(conn):
        return {a: {s: int(q) for s, q in sizes.items()}
                for a, sizes in calc.stocks_by_size(conn).items()}
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_stock_kinds() -> dict:
    """Итог по видам складов: WB свой, WB маркетплейса, Ozon свой, Ozon
    маркетплейса. Пустого вида нет — там стоит ноль и видно, что данных
    не было."""
    def inner(conn):
        out = {}
        for table, platform in (("stocks_wb", "wb"), ("stocks_ozon", "ozon")):
            snap = db.latest(conn, table)
            if not snap:
                continue
            for r in conn.execute(
                    f"SELECT kind, COUNT(*) c, SUM(qty) q FROM {table} "
                    f"WHERE snapshot=? GROUP BY kind", (snap,)):
                out[f"{platform}_{r['kind']}"] = {
                    "platform": platform, "kind": r["kind"],
                    "rows": int(r["c"] or 0), "qty": int(r["q"] or 0)}
        return out
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_warehouse_stocks() -> list:
    """Раскладка остатков по складам — как есть, без расчётов."""
    return _read(lambda conn: calc.stocks_by_warehouse(conn))


@st.cache_data(ttl="5m", show_spinner=False)
def load_penalties(days: int = 30) -> dict:
    def inner(conn):
        d = calc.penalties(conn, days=days)
        return {"count": d["count"], "amount": d["amount"], "due": d["due"],
                "by_kind": d["by_kind"], "by_article": d["by_article"],
                "by_month": d["by_month"], "rows": d["rows"]}
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_fabric() -> dict:
    def inner(conn):
        d = calc.fabric_order(conn)
        return {"params": d["params"], "price_set": d["price_set"],
                "horizon": list(d["horizon"]),
                "base_months": list(d["base_months"]),
                "totals": d["totals"], "by_article": d["by_article"]}
    return _read(inner)


@st.cache_data(ttl="30s", show_spinner=False)
def load_orders() -> dict:
    def inner(conn):
        snap = db.latest(conn, "orders")
        if not snap:
            return {"snapshot": None, "items": []}
        import sources.orders as so
        return {"snapshot": snap, "items": so.with_timer(conn, snap)}
    return _read(inner)


@st.cache_data(ttl="30s", show_spinner=False)
def load_orders_all() -> dict:
    """Снимок всех заказов (orders_all): последняя выгрузка за период."""
    def inner(conn):
        snap = db.latest(conn, "orders_all")
        if not snap:
            return {"snapshot": None, "items": []}
        rows = conn.execute(
            "SELECT * FROM orders_all WHERE snapshot=? "
            "ORDER BY created_at DESC", (snap,)).fetchall()
        return {"snapshot": snap, "items": [dict(r) for r in rows]}
    return _read(inner)



def ago(value: str | None) -> str:
    """«14.12.2026 10:30 (4 ч назад)» — чтобы возраст данных был виден сразу."""
    if not value:
        return "нет данных"
    try:
        # GitHub отдаёт время в UTC с «Z»: 2026-12-14T08:38:28Z. Без пересчёта
        # в местный пояс показали бы 08:38 вместо 11:38.
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is not None:
            when = when.astimezone().replace(tzinfo=None)
    except (ValueError, TypeError):
        return str(value)[:16]
    minutes = int((datetime.now() - when).total_seconds() // 60)
    if minutes < 1:
        human = "только что"
    elif minutes < 60:
        human = f"{minutes} мин назад"
    elif minutes < 24 * 60:
        human = f"{minutes // 60} ч назад"
    else:
        human = f"{minutes // (24 * 60)} дн назад"
    return f"{when.strftime('%d.%m.%Y %H:%M')} ({human})"


@st.cache_data(ttl="5m", show_spinner=False)
def load_data_time() -> str:
    """Когда последний раз успешно загружались данные с площадок.

    Берём самую позднюю запись из load_log, а не текущее время: иначе
    приложение врёт, будто цифры свежие, хотя они недельной давности.
    """
    def inner(conn):
        try:
            row = conn.execute(
                "SELECT MAX(updated) u FROM load_log WHERE status = 'ok'"
            ).fetchone()
        except Exception:
            return ""
        return (row["u"] if row and row["u"] else "") or ""
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_db_state() -> list[dict]:
    def inner(conn):
        checks = [
            ("Продажи WB", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                           "MIN(month) m1, MAX(month) m2 FROM wb_sales"),
            ("Возвраты WB", "SELECT COUNT(*) n, NULL a, NULL m1, NULL m2 "
                            "FROM wb_returns"),
            ("Продажи Ozon", "SELECT COUNT(*) n, COUNT(DISTINCT offer_id) a, "
                             "MIN(month) m1, MAX(month) m2 FROM ozon_sales"),
            ("Остатки WB", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                           "MAX(snapshot) m1, NULL m2 FROM stocks_wb"),
            ("Остатки МойСклад", "SELECT COUNT(*) n, COUNT(DISTINCT sku) a, "
                                 "MAX(snapshot) m1, NULL m2 FROM stocks_ms"),
            ("Размеры", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                        "MAX(period_end) m1, NULL m2 FROM wb_sizes"),
            ("Штрафы", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                       "MIN(day) m1, MAX(day) m2 FROM penalties"),
            ("Заказы", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                       "MAX(snapshot) m1, NULL m2 FROM orders"),
        ]
        out = []
        for label, sql in checks:
            r = conn.execute(sql).fetchone()
            out.append({"Таблица": label, "Строк": r["n"],
                        "Артикулов": r["a"] or 0,
                        "Период": (f"{r['m1']} … {r['m2']}"
                                   if r["m1"] and r["m2"]
                                   else (r["m1"] or "—"))})
        return out
    return _read(inner)


@st.cache_data(ttl="5m", show_spinner=False)
def load_settings() -> dict:
    return _read(lambda c: db.settings_dump(c))


def save_setting(key: str, value) -> None:
    """Записать настройку и сбросить кэш, чтобы страницы увидели новое."""
    conn = db.connect()
    try:
        db.set_setting(conn, key, value)
    finally:
        conn.close()
    st.cache_data.clear()


def refresh_all() -> None:
    st.cache_data.clear()
