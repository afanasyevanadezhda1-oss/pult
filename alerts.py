"""Предупреждения.

Каждое правило — отдельная функция с явным порогом из config.py.
Никаких свободных рассуждений: только заложенные условия.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

import config as C
import calc
import db


def collect(conn) -> list[dict]:
    """Список предупреждений: level, article, text, action."""
    out = []
    out += _low_cover(conn)
    out += _sharp_drop(conn)
    out += _dead_stock(conn)
    out += _bad_data(conn)
    out += _partial_months(conn)
    out += _no_article(conn)
    out += _overdue(conn)
    out += _penalties(conn)
    out += _no_data(conn)
    order = {"критично": 0, "внимание": 1, "информация": 2}
    out.sort(key=lambda x: (order.get(x["level"], 9), x["article"]))
    return out


def _low_cover(conn) -> list[dict]:
    """Низкое покрытие и пустой остаток при идущих продажах.

    Нет продаж — покрытие не считаем: такой артикул уходит в «залёжался».
    Артикула нет в снимке остатков — не утверждаем, что товара нет.
    """
    res = []
    for a, d in calc.cover_weeks(conn).items():
        if d.get("no_data") or d["per_week"] <= 0:
            continue
        w = d["weeks"]
        if d["stock"] == 0:
            res.append({"level": "критично", "article": a,
                        "text": f"остаток 0 шт при расходе "
                                f"{d['per_week']} шт/нед — товара нет",
                        "action": "срочно восполнить или снять с продажи"})
        elif w is not None and w < C.ALERT_COVER_WEEKS:
            res.append({"level": "критично" if w < 2 else "внимание",
                        "article": a,
                        "text": f"остаток {d['stock']} шт — это {w} недель "
                                f"при расходе {d['per_week']} шт/нед",
                        "action": "заказать товар или ткань"})
    return res


def _sharp_drop(conn) -> list[dict]:
    """Падение артикула заметно хуже общего падения продаж.

    Сравниваем только полные месяцы (неполный месяц даёт ложное «падение»)
    и вычитаем общий тренд: если весь бизнес просел на 48%, а артикул на 60%
    — это не проблема артикула. Тревожим, когда артикул падает больше
    общего спада на C.ALERT_DROP_EXTRA_PP процентных пунктов.
    """
    res = []
    full = calc.full_months(conn)
    if len(full) < 2:
        return res
    data = calc.sales_by_article(conn)

    prev_m, last_m = full[-2], full[-1]
    total_prev = sum(d.get(prev_m, {}).get("wb", 0)
                     + d.get(prev_m, {}).get("oz", 0) for d in data.values())
    total_last = sum(d.get(last_m, {}).get("wb", 0)
                     + d.get(last_m, {}).get("oz", 0) for d in data.values())
    market_drop = ((total_prev - total_last) / total_prev * 100
                   if total_prev else 0)

    for a, mm in data.items():
        if a == calc.NO_ARTICLE:
            continue
        prev = mm.get(prev_m, {})
        last = mm.get(last_m, {})
        p = prev.get("wb", 0) + prev.get("oz", 0)
        l = last.get("wb", 0) + last.get("oz", 0)
        if p < 10:
            continue
        drop = (p - l) / p * 100
        extra = drop - market_drop
        if drop >= C.ALERT_DROP_PCT and extra >= C.ALERT_DROP_EXTRA_PP:
            res.append({"level": "внимание", "article": a,
                        "text": f"{last_m}: {p} шт → {l} шт (−{drop:.0f}%), "
                                f"хуже общего спада ({market_drop:.0f}%) "
                                f"на {extra:.0f} п.п.",
                        "action": "проверить цену, остатки размеров, карточку"})
    return res


def _dead_stock(conn) -> list[dict]:
    """Нет продаж C.ALERT_DEAD_MONTHS полных месяцев, но остаток есть."""
    res = []
    st = db.latest(conn, "stocks_wb")
    if not st:
        return res
    full = calc.full_months(conn)
    if not full:
        return res
    take = full[-C.ALERT_DEAD_MONTHS:]
    sold = defaultdict(int)
    marks = ",".join("?" * len(take))
    for r in conn.execute(f"SELECT article,SUM(qty) AS q FROM wb_sales "
                          f"WHERE month IN ({marks}) GROUP BY article", take):
        sold[r["article"]] += r["q"]
    for r in conn.execute("SELECT article,SUM(qty) AS q FROM stocks_wb "
                          "WHERE snapshot=? GROUP BY article", (st,)):
        if r["q"] > 0 and sold.get(r["article"], 0) == 0:
            res.append({"level": "внимание", "article": r["article"],
                        "text": f"остаток {int(r['q'])} шт, продаж нет "
                                f"{C.ALERT_DEAD_MONTHS} месяцев",
                        "action": "распродать: цена, акция, вывод"})
    return res


def _bad_data(conn) -> list[dict]:
    """Месяцы с подозрительными данными — их нельзя использовать."""
    res = []
    for m, note in calc.bad_months(conn).items():
        res.append({"level": "критично", "article": "—",
                    "text": f"{m}: {note or 'данные подозрительны'}",
                    "action": "перезагрузить месяц"})
    return res


def _partial_months(conn) -> list[dict]:
    """Неполные месяцы: цифры занижены, в сравнениях не участвуют."""
    res = []
    for m, d in sorted(calc.month_completeness(conn).items()):
        if d["full"]:
            continue
        if not d["last_day"]:
            res.append({"level": "информация", "article": "—",
                        "text": f"{m}: данных нет",
                        "action": "загрузить месяц"})
        elif d["last_day"] < d["cal_last"]:
            res.append({"level": "информация", "article": "—",
                        "text": f"{m}: данные только по {d['last_day']} — "
                                f"месяц неполный, в сравнениях не участвует",
                        "action": "догрузить месяц"})
    return res


def _no_article(conn) -> list[dict]:
    """Продажи, у которых не определён артикул."""
    u = calc.unknown_article(conn)
    if not u["rows"]:
        return []
    return [{"level": "внимание", "article": calc.NO_ARTICLE,
             "text": f"{u['qty']} шт на {u['sum']} ₽ — артикул не определён "
                     f"(nmID нет в справочнике)",
             "action": "дозагрузить справочник nmID"}]


def _no_data(conn) -> list[dict]:
    """Источники, по которым данных нет вовсе."""
    res = []
    n_wb = conn.execute("SELECT COUNT(*) AS n FROM wb_sales").fetchone()["n"]
    if not n_wb:
        res.append({"level": "критично", "article": "—",
                    "text": "WB: продаж нет вообще",
                    "action": "загрузить продажи"})
    for table, name in (("stocks_wb", "WB"), ("stocks_ms", "МойСклад")):
        if db.latest(conn, table) is None:
            res.append({"level": "информация", "article": "—",
                        "text": f"{name}: остатков нет",
                        "action": f"загрузить остатки {name}"})
    return res


def _overdue(conn) -> list[dict]:
    """Просроченные заказы и те, у которых срок сегодня.

    Источник — снимок заказов (sources/orders.py). Если снимка нет,
    программа говорит об этом прямо, а не считает, что просрочек нет.
    """
    res = []
    snap = db.latest(conn, "orders")
    if not snap:
        res.append({"level": "информация", "article": "—",
                    "text": "заказов нет: не загружались",
                    "action": "python run.py orders"})
        return res
    import sources.orders as o
    items = o.with_timer(conn, snap)
    late = [x for x in items if x["overdue"]]
    soon = [x for x in items if 0 <= x["hours"] < C.ORDER_WARN_HOURS]
    if late:
        worst = late[0]
        res.append({"level": "критично", "article": "—",
                    "text": f"просрочено заказов: {len(late)} из {len(items)}; "
                            f"самый давний — {worst['marketplace']} "
                            f"{worst['order_id']} ({worst['timer']})",
                    "action": "отгрузить или связаться с площадкой"})
    if soon:
        res.append({"level": "внимание", "article": "—",
                    "text": f"срок меньше {C.ORDER_WARN_HOURS} ч у заказов: "
                            f"{len(soon)}",
                    "action": "собрать в первую очередь"})
    # заказы с просрочкой по конкретным артикулам
    for x in late[:10]:
        res.append({"level": "критично", "article": x["article"] or "—",
                    "text": f"{x['marketplace']} {x['order_id']}: "
                            f"{x['timer']}, {x['qty']} шт",
                    "action": "отгрузить"})
    return res


def _penalties(conn) -> list[dict]:
    """Крупные штрафы и рост удержаний месяц к месяцу."""
    res = []
    d = calc.penalties(conn, days=30)
    if not d["count"]:
        res.append({"level": "информация", "article": "—",
                    "text": "штрафов за 30 дней нет или не загружались",
                    "action": "python run.py penalties"})
        return res
    if d["due"] >= C.PENALTY_WARN_SUM:
        res.append({"level": "внимание", "article": "—",
                    "text": f"удержаний за 30 дней: {d['count']} шт на "
                            f"{d['due']:,.0f} ₽".replace(",", " "),
                    "action": "разобрать по видам и артикулам"})
    for a, v in list(d["by_article"].items())[:5]:
        if v["due"] >= C.PENALTY_WARN_SUM:
            res.append({"level": "внимание", "article": a,
                        "text": f"{v['count']} удержаний на "
                                f"{v['due']:,.0f} ₽".replace(",", " "),
                        "action": "проверить карточку и упаковку"})
    months = sorted(d["by_month"])
    if len(months) >= 2:
        prev, last = d["by_month"][months[-2]], d["by_month"][months[-1]]
        if prev["due"] > 0 and last["due"] > prev["due"] * 1.5:
            res.append({"level": "внимание", "article": "—",
                        "text": f"удержания выросли: {months[-2]} "
                                f"{prev['due']:,.0f} ₽ → {months[-1]} "
                                f"{last['due']:,.0f} ₽".replace(",", " "),
                        "action": "разобраться в причине"})
    return res


def render(alerts: list[dict]) -> list[str]:
    """Текст блока «Внимание» для отчёта."""
    if not alerts:
        return ["Проблем не найдено."]
    lines = []
    for a in alerts:
        lines.append(f"[{a['level']}] {a['article']}: {a['text']} → {a['action']}")
    return lines
