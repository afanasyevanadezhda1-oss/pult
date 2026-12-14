"""МойСклад: остатки по складам.

Внешний код варианта = «артикул_размер» — тот же формат, что на WB,
поэтому SKU совпадают между источниками.
"""
from __future__ import annotations

import time

import requests

import config as C
import db


def _headers():
    return {"Authorization": f"Bearer {C.require_token('ms')}",
            "Content-Type": "application/json"}


def load(conn, warehouse_name=None, refresh=False):
    today = __import__("datetime").date.today().isoformat()
    row = db.last_load(conn, "ms_stocks", today)
    if row and row["status"] == "ok" and not refresh:
        print(f"  МойСклад {today}: уже в базе")
        return

    # склад
    r = requests.get(f"{C.MS_URL}/entity/store", headers=_headers(), timeout=60)
    r.raise_for_status()
    stores = r.json().get("rows", [])
    if warehouse_name:
        target = [s for s in stores
                  if warehouse_name.lower() in s.get("name", "").lower()]
    else:
        target = stores
    if not target:
        print(f"  МойСклад: склад «{warehouse_name}» не найден")
        db.log(conn, "ms_stocks", today, 0, "error", "склад не найден")
        return
    store = target[0]["meta"]["href"]
    store_id = store.rstrip("/").split("/")[-1]
    print(f"  МойСклад: склад {target[0].get('name')}")

    # остатки
    rows = []
    offset = 0
    while True:
        r = requests.get(f"{C.MS_URL}/report/stock/all", headers=_headers(),
                         params={"filter": f"store={store}",
                                 "limit": 1000, "offset": offset},
                         timeout=120)
        if r.status_code == 412:
            print("  МойСклад: отчёт stock/all недоступен")
            db.log(conn, "ms_stocks", today, 0, "error", "412")
            return
        r.raise_for_status()
        batch = r.json().get("rows", [])
        for x in batch:
            href = (x.get("meta") or {}).get("href", "")
            eid = href.split("?")[0].rstrip("/").split("/")[-1]
            qty = float(x.get("stock", 0) or 0)
            if eid and qty:
                rows.append((eid, store_id, qty))
        if len(batch) < 1000:
            break
        offset += 1000
        time.sleep(1)

    # внешний код (sku) для каждого варианта
    sku_of = {}
    offset = 0
    while True:
        r = requests.get(f"{C.MS_URL}/entity/variant", headers=_headers(),
                         params={"limit": 1000, "offset": offset}, timeout=120)
        r.raise_for_status()
        batch = r.json().get("rows", [])
        for x in batch:
            sku_of[x["id"]] = str(x.get("externalCode") or x.get("code") or "")
        if len(batch) < 1000:
            break
        offset += 1000
        time.sleep(1)

    out = [(sku_of.get(eid, eid), store_id, q) for eid, store_id, q in rows]
    n = db.replace_stocks_ms(conn, today, out)
    db.log(conn, "ms_stocks", today, n, "ok")
    print(f"    строк остатков: {n}")
