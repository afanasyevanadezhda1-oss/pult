"""Ozon: отчёт о реализации, с защитой от дублирования страниц.

Известная ошибка (2026-10): API отдавал одну страницу 60 раз — 99 480 строк
вместо 1 658. Поэтому здесь:
  * страницы сравниваются по набору rowNumber — повтор останавливает цикл;
  * строки фильтруются по уже видным rowNumber;
  * итог месяца проверяется на аномалию и помечается статусом bad.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timezone

import requests

import config as C
import db


def _month(y, m):
    return {"month": m, "year": y, "limit": 1000, "page": 1}


def fetch_month(y, m, tries=4):
    """Одна страница + пагинация с защитой от повторов."""
    token = C.require_token("ozon_key")
    headers = {"Client-Id": C.require_token("ozon_client"),
               "Api-Key": token, "Content-Type": "application/json"}
    all_rows, page = [], 1
    seen_sig, seen_rn = set(), set()
    while page <= 60:
        body = {**_month(y, m), "page": page}
        r = None
        for i in range(tries):
            try:
                r = requests.post(f"{C.OZON_URL}/v2/finance/realization",
                                  headers=headers, json=body, timeout=300)
            except requests.RequestException as e:
                print(f"    сеть: {e}")
                time.sleep(8 * (i + 1))
                continue
            if r.status_code == 200:
                break
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After") or 15)
                print(f"    429: ждём {wait}с")
                time.sleep(wait + 3)
                continue
            print(f"    ERR {r.status_code}: {r.text[:150]}")
            return None, None
        if r is None or r.status_code != 200:
            return None, None

        rows = (r.json().get("result") or {}).get("rows") or []
        if not rows:
            break
        sig = frozenset(x.get("rowNumber") for x in rows)
        if sig in seen_sig:
            print(f"    стр.{page}: та же страница — остановка")
            break
        seen_sig.add(sig)

        fresh = []
        for x in rows:
            rn = x.get("rowNumber")
            if rn is not None:
                if rn in seen_rn:
                    continue
                seen_rn.add(rn)
            fresh.append(x)
        if not fresh:
            break
        all_rows.extend(fresh)
        if len(rows) < 1000:
            break
        page += 1
        time.sleep(1.5)
    return all_rows, len(seen_rn)


def load(conn, from_s, to_s, refresh=False, max_ratio=None):
    """Загрузка месяцев. Проверяем аномалию: строк больше, чем обычно в N раз."""
    max_ratio = max_ratio or C.ALERT_BAD_DATA_RATIO
    months = [f"{y}-{m:02d}" for y, m in
              __import__("sources.wb", fromlist=["month_range"]).month_range(
                  from_s, to_s)]
    # ожидаемое число строк — медиана уже загруженных месяцев
    known = [r["rows_unique"] for r in conn.execute(
        "SELECT rows_unique FROM ozon_months WHERE status='ok' "
        "ORDER BY month")]
    known.sort()
    typical = known[len(known) // 2] if known else 1000
    limit_rows = typical * max_ratio

    for key in months:
        row = db.last_load(conn, "ozon_sales", key)
        if row and row["status"] == "ok" and not refresh:
            print(f"  Ozon {key}: уже в базе")
            continue
        y, m = (int(x) for x in key.split("-"))
        print(f"  Ozon {key}: загрузка...")
        rows, unique = fetch_month(y, m)
        if rows is None:
            db.log(conn, "ozon_sales", key, 0, "error", "не получено")
            continue

        # агрегируем по offer_id
        agg = {}
        for x in rows:
            offer = str((x.get("item") or {}).get("offer_id") or "")
            if not offer:
                continue
            a = agg.setdefault(offer, [0, 0, 0.0])
            a[0] += int((x.get("delivery_commission") or {}).get("quantity") or 0)
            a[1] += int((x.get("return_commission") or {}).get("quantity") or 0)
            a[2] += float(x.get("seller_price_per_instance") or 0) * int(
                (x.get("delivery_commission") or {}).get("quantity") or 0)
        batch = [(o, key, v[0], v[1], v[2]) for o, v in agg.items()]

        status, note = "ok", ""
        if len(rows) > limit_rows:
            status = "bad"
            note = (f"строк {len(rows)} при обычном {typical} — "
                    f"данные подозрительны, не используем")
            print(f"    {key}: {note}")
        n = db.upsert_ozon_sales(conn, batch if status == "ok" else [])
        conn.execute(
            "INSERT OR REPLACE INTO ozon_months"
            "(month,rows_total,rows_unique,status,note,updated) VALUES (?,?,?,?,?,?)",
            (key, len(rows), unique, status, note,
             datetime.now(timezone.utc).isoformat(timespec="seconds")))
        conn.commit()
        db.log(conn, "ozon_sales", key, n, status, note)
        print(f"    {key}: строк {len(rows)}, уникальных {unique}, SKU {n}")
        time.sleep(2)


# ─────────────────────── остатки по складам ───────────────────────
def _stock_headers():
    return {"Client-Id": C.require_token("ozon_client"),
            "Api-Key": C.require_token("ozon_key"),
            "Content-Type": "application/json"}


def load_stocks(conn, refresh=False) -> int:
    """Остатки Ozon по складам: свободно к продаже и в резерве.

    Отчёт /v2/analytics/stock_on_warehouses отдаёт строку на пару
    «товар × склад», поэтому склад берётся прямо из ответа, без
    сопоставлений. item_code — артикул с размером через подчёркивание.
    """
    today = date.today().isoformat()
    row = db.last_load(conn, "stocks_ozon", today)
    if row and row["status"] == "ok" and not refresh:
        print(f"  Ozon остатки {today}: уже в базе")
        return row["rows"] or 0

    rows, offset, limit = [], 0, 1000
    for _ in range(100):
        body = {"limit": limit, "offset": offset}
        r = None
        for i in range(3):
            try:
                r = requests.post(f"{C.OZON_URL}/v2/analytics/stock_on_warehouses",
                                  headers=_stock_headers(), json=body, timeout=120)
            except requests.RequestException as e:
                print(f"    сеть: {e}")
                time.sleep(5 * (i + 1))
                continue
            if r.status_code == 200:
                break
            print(f"    остатки: {r.status_code} {r.text[:120]}")
            time.sleep(5 * (i + 1))
        if not r or r.status_code != 200:
            break
        got = (r.json().get("result") or {}).get("rows") or []
        for x in got:
            code = str(x.get("item_code") or "")
            art, _, size = code.partition("_")
            wh = str(x.get("warehouse_name") or "неизвестно")
            q = int(x.get("free_to_sell_amount") or 0)
            # резерв показываем отдельной строкой: он есть, но продать нельзя
            rows.append((code, art, size, wh, q, "fbo"))
            res = int(x.get("reserved_amount") or 0)
            if res:
                rows.append((code, art, size, wh + " (резерв)", res, "fbo"))
        if len(got) < limit:
            break
        offset += limit
        time.sleep(1)

    n = db.replace_stocks_ozon(conn, today, rows)
    db.log(conn, "stocks_ozon", today, n, "ok" if rows else "bad")
    print(f"    строк остатков Ozon: {n}")
    return n
