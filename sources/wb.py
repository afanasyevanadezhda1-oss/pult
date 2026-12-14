"""Wildberries: выкупы, возвраты, размеры, остатки.

Лимиты (соблюдаем, чтобы не исчерпать квоту):
  nm-report  — 20 отчётов в сутки на магазин, 3 запроса в минуту;
  statistics — 1 запрос в минуту.
Каждый месяц пишется в базу сразу, повторная загрузка пропускается.
"""
from __future__ import annotations

import csv
import io
import time
import uuid
import zipfile
from datetime import date, datetime, timedelta

import requests

import calc
import config as C
import db


def _post(url, body, tries=4):
    token = C.require_token("wb")
    for i in range(tries):
        try:
            r = requests.post(url, headers={"Authorization": token},
                              json=body, timeout=300)
        except requests.RequestException as e:
            print(f"    сеть: {e}")
            time.sleep(10 * (i + 1))
            continue
        if r.status_code in (200, 201, 204):
            return r
        if r.status_code == 429:
            wait = int(r.headers.get("X-RateLimit-Retry") or 25)
            print(f"    429: ждём {wait}с")
            time.sleep(wait + 3)
            continue
        print(f"    ERR {r.status_code}: {r.text[:150]}")
        return None
    return None


def _get(url, params=None, tries=4):
    token = C.require_token("wb")
    for i in range(tries):
        try:
            r = requests.get(url, headers={"Authorization": token},
                             params=params, timeout=600)
        except requests.RequestException as e:
            print(f"    сеть: {e}")
            time.sleep(10 * (i + 1))
            continue
        if r.status_code == 200:
            return r
        if r.status_code == 429:
            wait = int(r.headers.get("X-Ratelimit-Retry") or 60)
            print(f"    429: ждём {wait}с")
            time.sleep(wait + 3)
            continue
        print(f"    ERR {r.status_code}: {r.text[:150]}")
        return None
    return None


def month_end(y, m):
    import calendar
    return date(y, m, calendar.monthrange(y, m)[1])


def month_range(a, b):
    y1, m1 = (int(x) for x in a.split("-"))
    y2, m2 = (int(x) for x in b.split("-"))
    out, y, m = [], y1, m1
    while (y, m) <= (y2, m2):
        out.append((y, m))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


# ──────────────── справочник nmID → артикул ────────────────
def load_nmids(conn, refresh=False) -> dict:
    row = db.last_load(conn, "wb_nmids", "all")
    if row and not refresh:
        rows = conn.execute("SELECT DISTINCT nm_id, article FROM wb_sales")
        if rows.rowcount:
            return {r["nm_id"]: r["article"]
                    for r in conn.execute(
                        "SELECT nm_id, article FROM wb_sales")}
    r = _get(f"{C.WB_STAT}/orders", {"dateFrom":
             (date.today() - timedelta(days=1)).isoformat()})
    if r is None:
        print("  справочник nmID не получен")
        return {}
    data = r.json()
    mapping = {}
    for x in data:
        nm, art = str(x.get("nmId") or ""), str(x.get("supplierArticle") or "")
        if nm and art:
            mapping[nm] = art
    print(f"  справочник nmID: {len(mapping)}")
    db.log(conn, "wb_nmids", "all", len(mapping), "ok")
    return mapping


# ──────────────── выкупы по дням (nm-report) ────────────────
def _nm_report(y, m):
    """Один отчёт воронки по дням. Возвращает строки CSV или None."""
    e = month_end(y, m)
    end = e.isoformat()
    today = date.today().isoformat()
    if end > today:
        end = today                      # API не принимает дату в будущем
    if (y, m) > (date.today().year, date.today().month):
        return None
    r = _post(f"{C.WB_ANALYTICS}/downloads", {
        "id": str(uuid.uuid4()),
        "reportType": "DETAIL_HISTORY_REPORT",
        "userReportName": f"pult_{y}-{m:02d}",
        "params": {"startDate": f"{y}-{m:02d}-01", "endDate": end,
                   "timezone": "Europe/Moscow", "aggregationLevel": "day",
                   "skipDeletedNm": False}})
    if r is None:
        return None
    rid = r.json()["id"]
    for _ in range(40):
        time.sleep(6)
        st = _get(f"{C.WB_ANALYTICS}/downloads")
        if st is None:
            continue
        items = st.json()
        items = items.get("data") if isinstance(items, dict) else items
        for it in (items or []):
            if it.get("id") != rid:
                continue
            if it.get("status") == "SUCCESS":
                f = _get(f"{C.WB_ANALYTICS}/downloads/file/{rid}")
                if f is None:
                    return None
                z = zipfile.ZipFile(io.BytesIO(f.content))
                raw = z.read(z.namelist()[0])
                for enc in ("utf-8-sig", "utf-8", "cp1251"):
                    try:
                        return list(csv.DictReader(io.StringIO(raw.decode(enc))))
                    except UnicodeDecodeError:
                        continue
            if it.get("status") in ("FAILED", "ERROR"):
                return None
    print(f"    {y}-{m:02d}: отчёт не готов")
    return None


def load_sales(conn, from_s, to_s, refresh=False, nmids=None):
    """Выкупы WB за месяцы. Пишет в wb_sales, дубликаты невозможны (PK)."""
    nmids = nmids or load_nmids(conn)
    total = 0
    for y, m in month_range(from_s, to_s):
        key = f"{y}-{m:02d}"
        row = db.last_load(conn, "wb_sales", key)
        if row and row["status"] == "ok" and not refresh:
            print(f"  WB {key}: уже в базе")
            continue
        print(f"  WB {key}: загрузка...")
        rows = _nm_report(y, m)
        if rows is None:
            db.log(conn, "wb_sales", key, 0, "error", "отчёт не получен")
            continue
        mkey = f"{y}-{m:02d}"
        batch, seen = [], set()
        for x in rows:
            nm = str(x.get("nmID") or "")
            dt = str(x.get("dt") or "")
            if not nm or not dt.startswith(mkey):
                continue          # отчёт мог захватить лишний день
            art = nmids.get(nm, "")
            q = int(x.get("buyoutsCount") or 0)
            s = float(x.get("buyoutsSumRub") or 0)
            pk = (nm, dt)
            if pk in seen:
                continue          # защита от дублей
            seen.add(pk)
            batch.append((nm, art, dt, mkey, q, s))
        n = db.upsert_wb_sales(conn, batch)
        total += n
        db.log(conn, "wb_sales", key, n, "ok")
        print(f"    {key}: строк {n}")
        time.sleep(21)
    return total


# ──────────────── возвраты и размеры (90 дней) ────────────────
def load_returns_sizes(conn, refresh=False):
    """Один запрос statistics/sales: и возвраты, и размерная сетка."""
    row = db.last_load(conn, "wb_returns", "90d")
    if row and row["status"] == "ok" and not refresh:
        print("  WB возвраты/размеры: уже в базе")
        return
    start = (date.today() - timedelta(days=C.RETURN_WINDOW_DAYS)).isoformat()
    print(f"  WB продажи/возвраты: запрос с {start}...")
    r = _get(f"{C.WB_STAT}/sales", {"dateFrom": start, "flag": 0})
    if r is None:
        db.log(conn, "wb_returns", "90d", 0, "error", "не получено")
        return
    data = r.json()
    rets, sizes = [], {}
    for x in data:
        sale = str(x.get("saleID") or "")
        art = str(x.get("supplierArticle") or "")
        nm = str(x.get("nmId") or "")
        if sale.startswith("R"):
            rets.append((sale, nm, art, str(x.get("date") or "")[:10],
                         float(x.get("priceWithDisc") or 0)))
        else:
            size = str(x.get("techSize") or "").strip() or "?"
            sizes[(art, size)] = sizes.get((art, size), 0) + 1
    conn.execute("DELETE FROM wb_returns")
    conn.executemany("INSERT OR REPLACE INTO wb_returns"
                     "(sale_id,nm_id,article,day,price) VALUES (?,?,?,?,?)", rets)
    conn.commit()
    today = date.today().isoformat()
    db.replace_sizes(conn, today, [(a, s, q) for (a, s), q in sizes.items()])
    db.log(conn, "wb_returns", "90d", len(rets), "ok",
           f"размеров: {len(sizes)}")
    print(f"    возвратов {len(rets)}, размеров {len(sizes)}")


# ──────────────── остатки по складам ────────────────
def _barcodes(conn) -> dict:
    """Баркод → (sku, article, size).

    Главный источник — Google-таблица: там баркод стоит рядом с размером,
    по одному ШК на размер. Без неё размер в остатках терялся, потому что
    в заказах его нет. Заказы и остатки добавляем как запасной вариант.
    """
    out = {}
    try:
        from sources import catalog as cat

        book = cat.load()
        for bc, rec in (book.get("items") or {}).items():
            if rec.get("article"):
                out[bc] = (bc, rec["article"], rec.get("size") or "")
        if out:
            print(f"  баркодов из таблицы: {len(out)}")
    except Exception as e:                     # таблица недоступна — не падаем
        print(f"  таблица баркодов недоступна: {e}")
    # баркод из заказа: артикул берём прямо оттуда. Размер в заказах
    # не хранится, поэтому sku = артикул заказа, а базовый артикул
    # считаем по правилу calc.base_article — так покрытие считается
    # по всей размерной линейке, а не по одному размеру.
    for r in conn.execute("SELECT barcode, article FROM orders "
                          "WHERE barcode <> ''"):
        bc, art = str(r["barcode"]).strip(), str(r["article"] or "").strip()
        if bc and art:
            out.setdefault(bc, (art, calc.base_article(art), ""))
    for r in conn.execute("SELECT DISTINCT sku, article, size FROM stocks_wb "
                          "WHERE sku <> article"):
        sku, art, size = r["sku"], r["article"], r["size"] or ""
        out.setdefault(sku, (sku, art, size))
    return out


def load_stocks_fbs(conn, refresh=False) -> int:
    """Остатки на своих складах (FBS) — по каждому складу и баркоду.

    Десять запросов на все склады, лимит не мешает. Это самый быстрый
    способ увидеть, что реально лежит у вас, а не у маркетплейса.
    """
    today = (date.today() - timedelta(days=1)).isoformat()
    row = db.last_load(conn, "wb_stocks_fbs", today)
    if row and row["status"] == "ok" and not refresh:
        print(f"  Свои склады WB {today}: уже в базе")
        return row["rows"] or 0

    r = _get("https://marketplace-api.wildberries.ru/api/v3/warehouses")
    if r is None:
        print("  Список складов WB не получен")
        db.log(conn, "wb_stocks_fbs", today, 0, "error", "нет списка складов")
        return 0
    warehouses = r.json() or []
    print(f"  Своих складов WB: {len(warehouses)}")

    barcodes = _barcodes(conn)
    if not barcodes:
        print("  Баркоды неизвестны: сначала загрузите заказы")
        db.log(conn, "wb_stocks_fbs", today, 0, "bad", "нет баркодов")
        return 0
    skus = list(barcodes)
    print(f"  Баркодов к проверке: {len(skus)}")

    rows = []
    for w in warehouses:
        name = str(w.get("name") or "")
        for k in range(0, len(skus), 1000):
            chunk = skus[k:k + 1000]
            r = _post(f"https://marketplace-api.wildberries.ru"
                      f"/api/v3/stocks/{w['id']}", {"skus": chunk})
            if r is None:
                continue
            got = 0
            for x in (r.json().get("stocks") or []):
                amt = int(x.get("amount") or 0)
                if not amt:
                    continue
                sku, art, size = barcodes.get(str(x.get("sku")), ("", "", ""))
                if not sku:
                    continue
                rows.append((sku, art, size, name, amt, "seller"))
                got += 1
            print(f"    {name[:28]:30} позиций с остатком: {got}")

    n = db.replace_stocks_wb(conn, today, rows)
    db.log(conn, "wb_stocks_fbs", today, n, "ok" if rows else "bad")
    print(f"    строк остатков на своих складах: {n}")
    return n


def load_stocks(conn, refresh=False, top_n=30) -> int:
    """Остатки WB по складам маркетплейса (FBW) и своим складам.

    Склады маркетплейса WB отдаёт только в отчёте по карточке, один
    запрос на карточку и не чаще раза в минуту: 164 карточки — это
    почти три часа. Поэтому карточки обходим по порядку продаж, а
    свои склады грузятся отдельно и всегда (команда wb-fbs).
    """
    today = (date.today() - timedelta(days=1)).isoformat()
    row = db.last_load(conn, "wb_stocks", today)
    if row and row["status"] == "ok" and not refresh:
        print(f"  WB остатки {today}: уже в базе")
        return row["rows"] or 0

    nmids = load_nmids(conn)
    inv = {}
    for nm, art in nmids.items():
        inv.setdefault(art, nm)

    arts = [r["article"] for r in conn.execute(
        "SELECT article, SUM(qty) AS q FROM wb_sales WHERE article <> '' "
        "GROUP BY article ORDER BY q DESC")]
    todo = [inv[a] for a in arts if a in inv]
    if top_n:
        todo = todo[:top_n]
    print(f"  Карточек на складах WB: {len(todo)} (период {today})")

    rows = []
    for i, nm in enumerate(todo, 1):
        r = _post(f"{C.WB_STOCKS}/products/sizes", {
            "nmID": int(nm),
            "currentPeriod": {"start": today, "end": today},
            "stockType": "",
            "orderBy": {"field": "stockCount", "mode": "desc"},
            "includeOffice": True,
            "limit": 1000, "offset": 0})
        if r is None:
            print(f"    карточка {i}/{len(todo)}: нет ответа")
            time.sleep(70)
            continue
        art = nmids.get(nm, "")
        for s in ((r.json().get("data") or {}).get("sizes") or []):
            size = str(s.get("name") or "").strip()
            sku = f"{art}_{size}" if size else art
            for o in (s.get("offices") or []):
                m = o.get("metrics") or {}
                q = int(m.get("stockCount") or m.get("quantity") or 0)
                wh = str(o.get("officeName") or o.get("regionName")
                         or "неизвестно")
                rows.append((sku, art, size, wh, q, "wb"))
        if i % 5 == 0:
            print(f"    карточка {i}/{len(todo)}, строк {len(rows)}")
        time.sleep(65)                   # лимит аналитики

    n = db.replace_stocks_wb(conn, today, rows)
    db.log(conn, "wb_stocks", today, n, "ok" if rows else "bad",
           f"карточек: {len(todo)}")
    print(f"    строк остатков на складах WB: {n}")
    return n
