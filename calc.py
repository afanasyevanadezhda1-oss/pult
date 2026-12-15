"""Единый расчётный слой.

Все правила проекта живут здесь и только здесь. Отчёты и страницы
только показывают результат — ничего не пересчитывают.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

import config as C
import db

NO_ARTICLE = "(нет артикула)"


# ──────────────── продажи и возвраты ────────────────
def sales_by_article(conn) -> dict:
    """Артикул -> {месяц: {шт, сумма}} по WB + Ozon.

    Правило 1: продажа = выкупленный товар (WB buyoutsCount, Ozon qty_sold).
    Правило 2: возвраты — факт за 90 дней, раньше — оценка по доле.
    Правило 3: Ozon сводится с WB по артикулу без размера.
    Строки без артикула идут отдельным ключом NO_ARTICLE — не «?».
    """
    out = defaultdict(lambda: defaultdict(lambda: {"wb": 0, "oz": 0,
                                                   "sum": 0.0, "ret": 0}))
    for r in conn.execute("SELECT article,month,qty,revenue FROM wb_sales"):
        a = r["article"] or NO_ARTICLE
        out[a][r["month"]]["wb"] += r["qty"]
        out[a][r["month"]]["sum"] += r["revenue"]

    for r in conn.execute("SELECT offer_id,month,qty_sold,qty_return,revenue "
                          "FROM ozon_sales"):
        a = base_article(r["offer_id"]) or NO_ARTICLE
        out[a][r["month"]]["oz"] += r["qty_sold"]
        out[a][r["month"]]["sum"] += r["revenue"]

    # доля возвратов артикула за окно 90 дней (обе величины — за одно окно)
    cutoff = _days_ago(C.RETURN_WINDOW_DAYS)
    ret_ratio = defaultdict(lambda: {"ret": 0, "tot": 0})
    for r in conn.execute("SELECT article FROM wb_returns "
                          "WHERE day >= ? AND article IS NOT NULL "
                          "AND article <> ''", (cutoff,)):
        ret_ratio[r["article"]]["ret"] += 1
    for r in conn.execute("SELECT article,SUM(qty) AS q FROM wb_sales "
                          "WHERE day >= ? GROUP BY article", (cutoff,)):
        if r["article"]:
            ret_ratio[r["article"]]["tot"] += r["q"] or 0
    # Ozon: возвраты и продажи — за всё окно, что есть в отчётах
    oz_ret = defaultdict(int)
    for r in conn.execute("SELECT offer_id,SUM(qty_return) AS q "
                          "FROM ozon_sales GROUP BY offer_id"):
        a = base_article(r["offer_id"])
        if a:
            oz_ret[a] += r["q"] or 0
    for a, q in oz_ret.items():
        ret_ratio[a]["ret"] += q

    ratio = {}
    for a, d in ret_ratio.items():
        tot = d["tot"] + d["ret"]
        ratio[a] = (d["ret"] / tot) if tot else 0.0

    for a, months in out.items():
        for m, d in months.items():
            d["ret"] = round((d["wb"] + d["oz"]) * ratio.get(a, 0))
    return out


def _days_ago(n):
    return (date.today() - timedelta(days=n)).isoformat()


def base_article(offer_id: str) -> str:
    """Артикул Ozon без размера: «KM-F-001-Black_52» -> «KM-F-001-Black».

    На WB артикул хранится без размера, поэтому для сведения источников
    размер нужно снять. Полное значение остаётся в offer_id.
    """
    import re
    return re.sub(r"_\d+$", "", str(offer_id or ""))


def months_present(conn) -> list[str]:
    rows = conn.execute("SELECT DISTINCT month FROM wb_sales ORDER BY month")
    ms = [r["month"] for r in rows]
    rows = conn.execute("SELECT DISTINCT month FROM ozon_sales ORDER BY month")
    for r in rows:
        if r["month"] not in ms:
            ms.append(r["month"])
    return sorted(ms)


def month_completeness(conn) -> dict:
    """Полон ли месяц: последний день данных против последнего дня календаря.

    Неполный месяц нельзя сравнивать с полным — иначе любое падение продаж
    на границе месяца выглядит как обвал. Пример: ноябрь 2026 был выгружен
    25-го числа и дал 582 шт против обычных 3 000+.
    """
    import calendar
    out = {}
    for r in conn.execute("SELECT month, MAX(day) AS last_day FROM wb_sales "
                          "GROUP BY month"):
        m = r["month"]
        y, mo = (int(x) for x in m.split("-"))
        last = calendar.monthrange(y, mo)[1]
        got = str(r["last_day"] or "")
        full = got >= f"{m}-{last:02d}"
        if m == date.today().strftime("%Y-%m"):
            full = False          # текущий месяц всегда неполон
        out[m] = {"full": full, "last_day": got, "cal_last": f"{m}-{last:02d}"}
    # если WB по месяцу нет, но Ozon есть — месяц считается полным по Ozon
    for r in conn.execute("SELECT DISTINCT month FROM ozon_sales"):
        out.setdefault(r["month"], {"full": True, "last_day": "",
                                    "cal_last": ""})
    return out


def full_months(conn) -> list[str]:
    return [m for m, d in month_completeness(conn).items() if d["full"]]


def bad_months(conn) -> dict:
    """Месяцы, помеченные как подозрительные — их не используем."""
    return {r["month"]: r["note"] for r in conn.execute(
        "SELECT month,note FROM ozon_months WHERE status='bad'")}


def unknown_article(conn) -> dict:
    """Строки, где артикул не определён — показываем как «нет артикула»."""
    r = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(qty),0) q, "
                     "COALESCE(SUM(revenue),0) s FROM wb_sales "
                     "WHERE article='' OR article IS NULL").fetchone()
    return {"rows": r["n"], "qty": r["q"], "sum": round(r["s"])}


# ──────────────── сезонность ────────────────
def seasonality(conn, months=None) -> dict:
    """Коэффициент месяца = продажи месяца / среднемесячные.

    Берём только полные месяцы: неполный месяц занизил бы коэффициент.
    """
    data = sales_by_article(conn)
    months = months or full_months(conn)
    if not months:
        return {}
    totals = defaultdict(float)
    per_month = defaultdict(lambda: defaultdict(float))
    for a, mm in data.items():
        for m, d in mm.items():
            if m in months:
                v = d["wb"] + d["oz"]
                totals[m] += v
                per_month[a][m] = v
    avg = sum(totals.values()) / len(totals) if totals else 0
    # ключ коэффициента — номер месяца («01»…«12»), чтобы год не искажал
    coef = {f"{m[5:7]}": (totals[m] / avg if avg else 0) for m in months}
    return {"months": months, "coef": coef, "avg": avg,
            "by_article": per_month}


# ──────────────── прогноз ────────────────
def forecast(conn, months_back=6, coef=None) -> dict:
    """Прогноз на ближайшие C.FORECAST_MONTHS месяцев.

    База = среднее последних месяцев_back полных месяцев.
    Неполные месяцы не берём — иначе прогноз занижен.
    """
    data = sales_by_article(conn)
    full = full_months(conn)
    if not full:
        return {}

    base_months = full[-months_back:]
    per = defaultdict(lambda: defaultdict(float))
    for a, mm in data.items():
        for m, d in mm.items():
            if m in base_months:
                per[a][m] = d["wb"] + d["oz"]

    coef = coef or seasonality(conn)["coef"]

    out, horizon = {}, []
    cur = date.today()
    y, m = cur.year, cur.month
    for _ in range(C.FORECAST_MONTHS):
        m += 1
        if m > 12:
            m, y = 1, y + 1
        horizon.append(f"{y}-{m:02d}")

    for a, mm in per.items():
        vals = [v for v in mm.values() if v > 0]
        base = (sum(vals) / len(vals)) if vals else 0
        row = {}
        for hm in horizon:
            # ключ — номер месяца «01»…«12»; нет коэффициента — считаем 1.0,
            # иначе месяц молча обнулился бы
            k = coef.get(hm[5:7]) or 1.0
            row[hm] = round(base * k)
        out[a] = {"base": round(base), "months": row}
    return {"horizon": horizon, "base_months": base_months,
            "by_article": out}


# ──────────────── заказ ткани ────────────────
def fabric_order(conn, meters_per_item=None, width_cm=None,
                 stock_weeks=None, lead_weeks=None, waste_pct=None,
                 price=None) -> dict:
    """Заказ ткани.

    Формула (правило 4 в CLAUDE.md):
        изделий = прогноз на FORECAST_MONTHS месяцев
                + средний расход на срок (страховой запас + поставка)
        метры   = изделий × метраж на изделие × (1 + потери/100)
        сумма   = метры × цена за погонный метр

    Значения берутся по приоритету: аргумент → таблица settings → config.py.
    Так цену и метраж можно поменять командой и не вводить заново.
    Если цена не задана, сумма не считается: программа скажет об этом,
    а не покажет ноль.
    """
    def num(arg, key, default, cast=float):
        if arg is not None:
            return cast(arg)
        raw = db.get_setting(conn, key)
        if raw is None:
            return default
        try:
            return cast(raw)
        except (TypeError, ValueError):
            return default

    mpi = num(meters_per_item, "fabric.mpi", C.FABRIC_METERS_PER_ITEM)
    width = num(width_cm, "fabric.width", 150, int)
    sw = num(stock_weeks, "fabric.stock_weeks", C.STOCK_WEEKS, int)
    lw = num(lead_weeks, "fabric.lead_weeks", C.LEAD_WEEKS, int)
    waste = num(waste_pct, "fabric.waste_pct", C.WASTE_PCT)
    price = num(price, "fabric.price", C.FABRIC_PRICE)
    name = db.get_setting(conn, "fabric.name") or C.FABRIC_NAME

    fc = forecast(conn)
    k_weeks = (sw + lw) / (4.345 * C.FORECAST_MONTHS)

    out = {}
    tot = {"items": 0.0, "meters": 0.0, "forecast": 0.0, "amount": 0.0}
    for a, d in fc.get("by_article", {}).items():
        f_sum = sum(d["months"].values())
        reserve = d["base"] * k_weeks          # запас на недели страха и поставки
        items = f_sum + reserve
        meters = items * mpi * (1 + waste / 100)
        out[a] = {"forecast": round(f_sum), "reserve": round(reserve),
                  "items": round(items), "meters": round(meters, 1),
                  "amount": round(meters * price) if price else None}
        tot["items"] += items
        tot["meters"] += meters
        tot["forecast"] += f_sum
        if price:
            tot["amount"] += meters * price

    return {"params": {"name": name, "meters_per_item": mpi, "width_cm": width,
                       "stock_weeks": sw, "lead_weeks": lw,
                       "waste_pct": waste, "price": price},
            "price_set": bool(price),
            "horizon": fc.get("horizon", []),
            "base_months": fc.get("base_months", []),
            "totals": {"items": round(tot["items"]),
                       "meters": round(tot["meters"], 1),
                       "forecast": round(tot["forecast"]),
                       "amount": round(tot["amount"]) if price else None},
            "by_article": out}


def size_split(conn) -> dict:
    """Доли размеров по факту за окно 90 дней."""
    rows = conn.execute("SELECT article,size,qty FROM wb_sizes "
                        "WHERE period_end=(SELECT MAX(period_end) FROM wb_sizes)")
    tot = defaultdict(int)
    per = defaultdict(lambda: defaultdict(int))
    for r in rows:
        per[r["article"]][r["size"]] += r["qty"]
        tot[r["size"]] += r["qty"]
    grand = sum(tot.values())
    shares = {a: {s: q / sum(v.values()) for s, q in v.items()}
              for a, v in per.items()} if grand else {}
    return {"sizes": dict(tot), "shares": shares, "total": grand}



# ──────────────── штрафы ────────────────
def penalties(conn, days=30, kind=None) -> dict:
    """Итоги по штрафам за период: всего, к удержанию, по видам и артикулам.

    Удержания «подмены/вложение» не привязаны к заказу (WB отдаёт только
    nmId), поэтому в разрезе артикула они показаны отдельно от FBS-штрафов.
    """
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    sql = ("SELECT kind, day, nm_id, article, relates, supply, srid, amount,"
           " reversal, due, subject, details FROM penalties WHERE day >= ?")
    args = [cutoff]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    rows = conn.execute(sql, args).fetchall()

    by_kind = defaultdict(lambda: [0, 0.0])
    by_article = defaultdict(lambda: [0, 0.0])
    by_month = defaultdict(lambda: [0, 0.0])
    total = due = 0.0
    for r in rows:
        total += r["amount"]
        due += r["due"]
        k = by_kind[r["kind"]]
        k[0] += 1
        k[1] += r["due"]
        a = by_article[r["article"] or "(нет артикула)"]
        a[0] += 1
        a[1] += r["due"]
        m = str(r["day"] or "")[:7]
        if m:
            mm = by_month[m]
            mm[0] += 1
            mm[1] += r["due"]
    return {"rows": [dict(r) for r in rows], "count": len(rows),
            "amount": round(total, 2), "due": round(due, 2),
            "by_kind": {k: {"count": v[0], "due": round(v[1], 2)}
                        for k, v in sorted(by_kind.items(),
                                           key=lambda kv: -kv[1][1])},
            "by_article": {k: {"count": v[0], "due": round(v[1], 2)}
                           for k, v in sorted(by_article.items(),
                                              key=lambda kv: -kv[1][1])},
            "by_month": {k: {"count": v[0], "due": round(v[1], 2)}
                         for k, v in sorted(by_month.items())}}


def penalty_by_article(conn, days=30) -> dict:
    """Артикул -> сумма к удержанию (для связи с продажами)."""
    d = penalties(conn, days)["by_article"]
    return {k: v["due"] for k, v in d.items()}


# ──────────────── остатки и покрытие ────────────────
def stock_totals(conn) -> dict:
    """Остаток по артикулу со всех складов: WB (склады и свои) + Ozon.

    Одна функция на все вопросы «сколько у нас есть»: покрытие,
    предупреждения и страницы берут цифру отсюда, поэтому в отчёте
    и в приложении не может быть разных остатков.
    """
    out = {}

    def add(article, platform, qty):
        if not article:
            return
        d = out.setdefault(article, {"wb": 0, "ozon": 0})
        d[platform] += int(qty or 0)

    for table, platform in (("stocks_wb", "wb"), ("stocks_ozon", "ozon")):
        snap = db.latest(conn, table)
        if not snap:
            continue
        for r in conn.execute(
                f"SELECT article, SUM(qty) AS q FROM {table} "
                f"WHERE snapshot=? GROUP BY article", (snap,)):
            add(r["article"], platform, r["q"])

    for a, d in out.items():
        d["total"] = d["wb"] + d["ozon"]
    return out


def stocks_by_warehouse(conn) -> list:
    """Раскладка остатков: площадка → склад → артикул → количество.

    Склад маркетплейса и свой склад различаются полем kind:
    WB — wb (склад WB) | seller (свой), Ozon — fbo (склад Ozon) | fbs (свой).
    """
    rows = []
    for table, platform in (("stocks_wb", "WB"), ("stocks_ozon", "Ozon")):
        snap = db.latest(conn, table)
        if not snap:
            continue
        for r in conn.execute(
                f"SELECT sku, article, size, warehouse, qty, kind FROM {table} "
                f"WHERE snapshot=? ORDER BY warehouse, article", (snap,)):
            rows.append({
                "platform": platform,
                "kind": r["kind"],
                "warehouse": r["warehouse"],
                "article": r["article"],
                "size": r["size"] or "",
                "qty": int(r["qty"]),
            })
    return rows


def size_of_offer(offer_id: str) -> tuple[str, str]:
    """«KM-F-001-Blue_52» → ("KM-F-001-Blue", "52").

    Размер у Ozon зашит в артикул: последняя часть после последнего
    подчёркивания, если это число.
    """
    off = str(offer_id or "").strip()
    if "_" not in off:
        return off, ""
    head, _, tail = off.rpartition("_")
    return (head, tail) if tail.isdigit() else (off, "")


def ozon_article(article: str, size: str) -> str:
    """Артикул Ozon из артикула и размера: («KM-F-001-Blue», «44») →
    «KM-F-001-Blue_44».

    У Ozon размер зашит в артикул через подчёркивание (обратное к
    size_of_offer). Без размера артикул остаётся как есть.
    """
    art = str(article or "").strip()
    sz = str(size or "").strip()
    if not sz or sz == "—":
        return art
    return f"{art}_{sz}"


def sales_by_size(conn) -> dict:
    """Артикул → размер → {"ozon": шт, "wb": шт} + метка периода.

    Источники разные, и это видно в ответе:
      Ozon — продажи по месяцам, размер берём из артикула;
      WB   — размерная сетка за окно 90 дней из statistics/sales,
             по месяцам её нет, поэтому период один.
    """
    out: dict[str, dict] = {}
    months = set()

    for r in conn.execute("SELECT offer_id,month,qty_sold FROM ozon_sales"):
        art, size = size_of_offer(r["offer_id"])
        if not art:
            continue
        months.add(r["month"])
        d = out.setdefault(art, {})
        e = d.setdefault(size or "—", {"ozon": 0, "wb": 0})
        e["ozon"] += int(r["qty_sold"] or 0)

    row = conn.execute("SELECT MAX(period_end) p FROM wb_sizes").fetchone()
    wb_period = row["p"] if row else None
    if wb_period:
        for r in conn.execute(
                "SELECT article,size,qty FROM wb_sizes WHERE period_end=?",
                (wb_period,)):
            if not r["article"]:
                continue
            d = out.setdefault(r["article"], {})
            e = d.setdefault(r["size"] or "—", {"ozon": 0, "wb": 0})
            e["wb"] += int(r["qty"] or 0)

    return {"items": out, "ozon_months": sorted(months),
            "wb_period": wb_period}


def stocks_by_size(conn) -> dict:
    """Артикул → размер → {"wb": шт, "ozon": шт}.

    Размер приходит с площадок: Ozon — из артикула, WB — из Google-таблицы
    (баркод на каждый размер). Без размера остаётся строка «—»: так видно,
    где справочник не покрыт, вместо молчаливого нуля.
    """
    out: dict[str, dict] = {}
    for table, key in (("stocks_wb", "wb"), ("stocks_ozon", "ozon")):
        snap = db.latest(conn, table)
        if not snap:
            continue
        for r in conn.execute(
                f"SELECT article,size,qty FROM {table} WHERE snapshot=?",
                (snap,)):
            art = r["article"] or NO_ARTICLE
            size = (r["size"] or "").strip() or "—"
            d = out.setdefault(art, {})
            d[size] = d.get(size, 0) + int(r["qty"] or 0)
    return out


def cover_weeks(conn, article=None) -> dict:
    """Недель покрытия = остаток / средний недельный расход."""
    totals = stock_totals(conn)
    if not totals:
        return {}
    cur = date.today()
    cur_key = cur.strftime("%Y-%m")
    per = defaultdict(lambda: defaultdict(float))
    for r in conn.execute("SELECT article,month,qty FROM wb_sales "
                          "WHERE month < ?", (cur_key,)):
        per[r["article"]][r["month"]] += r["qty"]
    months = months_present(conn)
    full = [m for m in months if m < cur_key][-6:]
    if not full:
        return {}
    # артикулы, по которым есть остаток хотя бы на одной площадке
    in_snapshot = set(totals)

    out = {}
    for a, mm in per.items():
        if article and a != article:
            continue
        # делим на месяцы, где были продажи: иначе новый артикул
        # получает заниженный расход и не попадает в дефицит
        vals = [mm.get(m, 0) for m in full]
        active = [v for v in vals if v > 0] or vals
        avg_week = sum(active) / (len(active) * 4.345)
        if a not in in_snapshot:
            # снимок не покрывает этот артикул — данных об остатке нет
            out[a] = {"stock": None, "per_week": round(avg_week, 1),
                      "weeks": None, "no_data": True}
            continue
        t = totals[a]
        qty = t["total"]
        out[a] = {"stock": qty, "wb": t["wb"], "ozon": t["ozon"],
                  "per_week": round(avg_week, 1),
                  "weeks": round(qty / avg_week, 1) if avg_week else None,
                  "no_data": False}

    # остаток есть, а продаж не было: товар лежит и не двигается —
    # это важнее молчания, поэтому показываем отдельной строкой
    for a in totals:
        if a in out or (article and a != article):
            continue
        t = totals[a]
        out[a] = {"stock": t["total"], "wb": t["wb"], "ozon": t["ozon"],
                  "per_week": 0.0, "weeks": None, "no_data": False}
    return out
