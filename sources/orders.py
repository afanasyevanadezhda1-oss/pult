"""Заказы FBS: Wildberries и Ozon, со сроком отгрузки.

Срок отгрузки:
  Ozon        — shipment_date_without_delay («отгрузка без просрочки»):
                именно после него площадка считает просрочку и штраф.
                shipment_date — расчётный слот по тарифу, не годится.
  Wildberries — API срок сборки не отдаёт (в спецификации orders-fbs такого
                поля нет). Считаем createdAt + WB_SLA_HOURS — один норматив
                на все склады, задаётся в config.py.

Просроченным считается заказ, у которого срок уже прошёл, а отгрузки не было.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import requests

import config as C
import db

WB_URL = "https://marketplace-api.wildberries.ru"
OZON_URL = "https://api-seller.ozon.ru"
MAX_CHUNK_DAYS = 30

# статусы, при которых заказ уже не «висит» на сборке
WB_DONE = {"canceled", "canceled_by_client", "declined_by_client", "cancel",
           "defect", "sold", "sorted", "ready_for_pickup",
           "accepted_by_carrier", "sent_to_carrier"}
OZON_ACTIVE = {"awaiting_packaging", "awaiting_deliver", "awaiting_registration"}

WB_STATUS_RU = {
    "new": "новый", "confirm": "на сборке", "complete": "отгружен",
    "cancel": "отменён", "waiting": "ожидает сборки", "sorted": "отсортирован",
    "sold": "выкуп", "canceled": "отменён", "canceled_by_client": "отменён клиентом",
    "declined_by_client": "отклонён клиентом", "defect": "брак",
    "ready_for_pickup": "готов к выдаче", "sent_to_carrier": "передан в доставку",
    "accepted_by_carrier": "принят перевозчиком",
}
OZON_STATUS_RU = {
    "awaiting_registration": "ожидает регистрации",
    "awaiting_packaging": "ожидает упаковки",
    "awaiting_deliver": "ожидает отгрузки",
}


def _req(method, url, headers, params=None, body=None, attempts=4):
    for attempt in range(1, attempts + 1):
        try:
            r = requests.request(method, url, headers=headers, params=params,
                                 json=body, timeout=90)
        except requests.RequestException as e:
            print(f"    сеть: {e}, повтор {attempt}/{attempts}")
            time.sleep(3 * attempt)
            continue
        if r.status_code in (200, 204):
            try:
                return r.json()
            except ValueError:
                return {}
        if r.status_code == 429:
            wait = 30
            for key in ("X-RateLimit-Retry", "Retry-After", "X-RateLimit-Reset"):
                raw = r.headers.get(key)
                if raw:
                    try:
                        wait = int(float(raw)) + 5
                    except ValueError:
                        pass
                    break
            print(f"    429: ждём {wait} с")
            time.sleep(min(wait, 120))
            continue
        if r.status_code >= 500:
            print(f"    ERR {r.status_code}: {r.text[:120]}")
            time.sleep(3 * attempt)
            continue
        print(f"    ERR {r.status_code}: {r.text[:160]}")
        return None
    return None


def _dt(value):
    if not value:
        return None
    txt = str(value).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(txt)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ──────────────── Wildberries ────────────────
def _wb_orders(days):
    h = {"Authorization": C.require_token("wb")}
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=days)
    out, seen = [], set()
    chunk = start
    while chunk < now:
        end = min(chunk + timedelta(days=MAX_CHUNK_DAYS), now)
        nxt = 0
        while True:
            d = _req("GET", f"{WB_URL}/api/v3/orders", h,
                     params={"dateFrom": int(chunk.timestamp()),
                             "dateTo": int(end.timestamp()),
                             "limit": 1000, "next": nxt})
            if d is None:
                return out
            page = d.get("orders") or []
            for o in page:
                oid = o.get("id")
                if oid and oid not in seen:
                    seen.add(oid)
                    out.append(o)
            nxt = d.get("next") or 0
            if not page or not nxt:
                break
            time.sleep(0.3)
        chunk = end
    print(f"    WB заказов: {len(out)}")
    return out


def _wb_statuses(ids):
    h = {"Authorization": C.require_token("wb")}
    res = {}
    for i in range(0, len(ids), 1000):
        d = _req("POST", f"{WB_URL}/api/v3/orders/status", h,
                 body={"orders": ids[i:i + 1000]})
        if d:
            for o in d.get("orders") or []:
                res[o.get("id")] = o
        time.sleep(0.3)
    return res


def _wb_warehouses():
    d = _req("GET", f"{WB_URL}/api/v3/warehouses",
             {"Authorization": C.require_token("wb")})
    rows = d if isinstance(d, list) else (d or {}).get("warehouses") or []
    return {w.get("id"): (w.get("name") or f"ID {w.get('id')}") for w in rows}


def fetch_wb(days: int) -> list[tuple]:
    orders = _wb_orders(days)
    if not orders:
        return []
    st = _wb_statuses([o["id"] for o in orders])
    whs = _wb_warehouses()
    rows = []
    for o in orders:
        s = st.get(o["id"]) or {}
        supplier = (s.get("supplierStatus") or "").lower()
        wb_st = (s.get("wbStatus") or "").lower()
        if wb_st in WB_DONE or supplier not in ("new", "confirm"):
            continue                      # уже не висит на сборке
        created = _dt(o.get("createdAt"))
        if not created:
            continue
        deadline = created + timedelta(hours=C.WB_SLA_HOURS)
        rows.append((
            "Wildberries", str(o.get("id")), str(o.get("rid") or ""),
            supplier or wb_st,
            " / ".join(x for x in (WB_STATUS_RU.get(supplier, supplier),
                                   WB_STATUS_RU.get(wb_st, wb_st)) if x),
            whs.get(o.get("warehouseId")) or f"ID {o.get('warehouseId')}",
            str(o.get("article") or ""), 1,
            str((o.get("skus") or [""])[0] or ""), str(o.get("supplyId") or ""),
            created.isoformat(), deadline.isoformat(),
            f"норматив {C.WB_SLA_HOURS} ч от заказа"))
    return rows


# ──────────────── Ozon ────────────────
def _ozon_headers():
    return {"Client-Id": C.require_token("ozon_client"),
            "Api-Key": C.require_token("ozon_key"),
            "Content-Type": "application/json"}


def fetch_ozon(days: int) -> list[tuple]:
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=days)
    postings, seen = [], set()
    chunk = start
    while chunk < now:
        end = min(chunk + timedelta(days=MAX_CHUNK_DAYS), now)
        cursor = ""
        while True:
            d = _req("POST", f"{OZON_URL}/v4/posting/fbs/list", _ozon_headers(),
                     body={"dir": "asc", "limit": 100, "cursor": cursor,
                           "filter": {"since": chunk.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                      "to": end.strftime("%Y-%m-%dT%H:%M:%SZ")}})
            if d is None:
                return _ozon_rows(postings)
            page = d.get("postings") or []
            for p in page:
                key = p.get("posting_number")
                if key and key not in seen:
                    seen.add(key)
                    postings.append(p)
            cursor = d.get("cursor") or ""
            if not page or not d.get("has_next") or not cursor:
                break
            time.sleep(0.3)
        chunk = end
    print(f"    Ozon отправлений: {len(postings)}")
    return _ozon_rows(postings)


def _ozon_rows(postings) -> list[tuple]:
    rows = []
    for p in postings:
        status = (p.get("status") or "").lower()
        if status not in OZON_ACTIVE:
            continue
        if "cancel" in (p.get("substatus") or "").lower():
            continue
        created = _dt(p.get("in_process_at")) or _dt(p.get("created_at"))
        deadline = (_dt(p.get("shipment_date_without_delay"))
                    or _dt(p.get("shipment_date")))
        if not created or not deadline:
            continue
        wh = p.get("delivery_method") or {}
        products = p.get("products") or [{}]
        bars = p.get("barcodes")
        rows.append((
            "Ozon", str(p.get("posting_number") or ""),
            str(p.get("order_number") or ""), status,
            OZON_STATUS_RU.get(status, status),
            str(wh.get("warehouse") or ""),
            str(products[0].get("offer_id") or ""),
            sum(int(pr.get("quantity") or 0) for pr in products),
            (bars.get("upper_barcode", "") if isinstance(bars, dict) else ""),
            "", created.isoformat(), deadline.isoformat(),
            "Ozon: отгрузка без просрочки"))
    return rows


def fetch(conn, days: int = 30, refresh: bool = False) -> int:
    """Загрузить заказы обеих площадок снимком на сегодня."""
    snapshot = datetime.now().astimezone().isoformat(timespec="minutes")
    row = db.last_load(conn, "orders", snapshot[:10])
    if row and row["status"] == "ok" and not refresh:
        print(f"  Заказы: уже загружены сегодня ({row['rows']} строк)")
        return row["rows"]

    print(f"  Заказы за {days} дней...")
    rows = []
    try:
        rows += fetch_wb(days)
    except SystemExit as e:
        print(f"    WB пропущен: {e}")
    try:
        rows += fetch_ozon(days)
    except SystemExit as e:
        print(f"    Ozon пропущен: {e}")

    n = db.replace_orders(conn, snapshot, rows)
    db.log(conn, "orders", snapshot[:10], n, "ok")
    print(f"    неотправленных заказов: {n}")
    return n


# ──────────────── расчёт просрочки ────────────────
MSK = timezone(timedelta(hours=3))


def _parse_snap(snapshot: str):
    """Момент снимка. Без смещения считаем МСК — так снимки писал старый
    скрипт, и так же записываются перенесённые Excel-снимки."""
    d = _dt(snapshot)
    if d is None:
        return datetime.now(MSK)
    return d if d.tzinfo else d.replace(tzinfo=MSK)


def with_timer(conn, snapshot: str | None = None) -> list[dict]:
    """Заказы с таймером: сколько осталось или на сколько просрочено.

    Таймер считается на момент снимка, а не против текущего времени:
    снимок — это состояние на определённую минуту. Для свежего снимка
    момент снимка и есть «сейчас»; для старого он покажет честное состояние
    на тот момент, а не ложную просрочку за все дни с тех пор.
    """
    snapshot = snapshot or db.latest(conn, "orders")
    if not snapshot:
        return []
    moment = _parse_snap(snapshot)
    out = []
    for r in conn.execute("SELECT * FROM orders WHERE snapshot=?", (snapshot,)):
        deadline = _dt(r["deadline_at"])
        if not deadline:
            continue
        minutes = int((deadline - moment).total_seconds() // 60)
        m = abs(minutes)
        if m >= 24 * 60:
            span = f"{m // (24 * 60)} дн {(m % (24 * 60)) // 60} ч"
        else:
            span = f"{m // 60} ч {m % 60:02d} мин"
        out.append({
            "marketplace": r["marketplace"], "order_id": r["order_id"],
            "srid": r["srid"], "status": r["status_ru"],
            "warehouse": r["warehouse"], "article": r["article"],
            "qty": r["qty"], "barcode": r["barcode"], "supply": r["supply"],
            "created": r["created_at"], "deadline": r["deadline_at"],
            "deadline_src": r["deadline_src"],
            "minutes": minutes, "hours": minutes / 60,
            "timer": ("осталось " if minutes >= 0 else "просрочено ") + span,
            "overdue": minutes < 0,
        })
    out.sort(key=lambda x: x["minutes"])
    return out


def snapshot_age(conn, snapshot: str | None = None) -> dict:
    """Насколько снимок заказов свежий на текущий момент."""
    snapshot = snapshot or db.latest(conn, "orders")
    if not snapshot:
        return {"snapshot": None, "hours": None, "stale": True}
    hours = (datetime.now(MSK) - _parse_snap(snapshot)).total_seconds() / 3600
    return {"snapshot": snapshot, "hours": round(hours, 1),
            "stale": hours > 24}
