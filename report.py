"""Excel-отчёт. Только показывает результат расчётов из calc.py."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

import alerts
import calc
import config as C
import db

TITLE = Font(bold=True, size=16, color="1F3864")
SUB = Font(italic=True, size=10, color="595959")
H2 = Font(bold=True, size=12, color="1F3864")
HDR_F = Font(bold=True, color="FFFFFF")
HDR_FILL = PatternFill("solid", start_color="1F3864")
ALERT_FILL = PatternFill("solid", start_color="FFC7CE")
WARN_FILL = PatternFill("solid", start_color="FFEB9C")
TOT_F = Font(bold=True)
TOT_FILL = PatternFill("solid", start_color="D9E1F2")
BDR = Border(*[Side(style="thin", color="BFBFBF")] * 4)
NUM = "#,##0"
MONEY = "#,##0 ₽"


def _hdr(ws, row, values, widths=None):
    for i, v in enumerate(values, 1):
        c = ws.cell(row=row, column=i, value=v)
        c.font, c.fill, c.border = HDR_F, HDR_FILL, BDR
        c.alignment = Alignment(horizontal="center", wrap_text=True)
    if widths:
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w


def build(conn, out_path=None) -> str:
    out = Path(out_path or (C.OUT_DIR / f"pult_{date.today():%Y-%m-%d}.xlsx"))
    wb = Workbook()

    # ── Лист «Внимание» ──
    ws = wb.active
    ws.title = "Внимание"
    ws.sheet_properties.tabColor = "C00000"
    ws["A1"] = "Требует внимания"
    ws["A1"].font = TITLE
    ws["A2"] = f"Обновлено {date.today():%d.%m.%Y}. Пороги: остаток < {C.ALERT_COVER_WEEKS} нед., падение > {C.ALERT_DROP_PCT}%"
    ws["A2"].font = SUB
    _hdr(ws, 4, ["Уровень", "Артикул", "Что нашли", "Что сделать"],
         [14, 24, 62, 40])
    al = alerts.collect(conn)
    r = 5
    for a in al:
        fill = ALERT_FILL if a["level"] == "критично" else WARN_FILL
        for i, v in enumerate((a["level"], a["article"], a["text"], a["action"]), 1):
            c = ws.cell(row=r, column=i, value=v)
            c.fill, c.border = fill, BDR
            c.alignment = Alignment(wrap_text=True, vertical="top")
        r += 1
    if not al:
        ws.cell(row=r, column=1, value="Проблем не найдено")

    # ── Лист «Продажи» ──
    ws = wb.create_sheet("Продажи")
    ws.sheet_properties.tabColor = "1F3864"
    ws["A1"] = "Продажи по артикулам (выкупленное)"
    ws["A1"].font = TITLE
    ws["A2"] = "Продажа = выкупленный товар. Заказы в пути и отмены не учтены."
    ws["A2"].font = SUB
    data = calc.sales_by_article(conn)
    months = calc.months_present(conn)
    bad = calc.bad_months(conn)
    part = {m for m, d in calc.month_completeness(conn).items() if not d["full"]}
    hdr_months = [f"{m} (неполн.)" if m in part else m for m in months]
    _hdr(ws, 4, ["Артикул", "WB", "Ozon", "Возвраты (оценка)",
                 "Чистыми", "Сумма"] + hdr_months,
         [24, 9, 9, 14, 10, 14] + [8] * len(months))
    r = 5
    order = [a for a in sorted(data) if a != calc.NO_ARTICLE]
    if calc.NO_ARTICLE in data:
        order.append(calc.NO_ARTICLE)      # без артикула — всегда в конце
    for a in order:
        mm = data[a]
        w = sum(v["wb"] for v in mm.values())
        o = sum(v["oz"] for v in mm.values())
        rt = sum(v["ret"] for v in mm.values())
        s = sum(v["sum"] for v in mm.values())
        vals = [a, w, o, rt, w + o - rt, round(s)] + [
            mm.get(m, {}).get("wb", 0) + mm.get(m, {}).get("oz", 0)
            for m in months]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BDR
            if i in (2, 3, 4, 5):
                c.number_format = NUM
            if i == 6:
                c.number_format = MONEY
        r += 1
    ws.freeze_panes = "B5"

    # ── Лист «Остатки» ──
    ws = wb.create_sheet("Остатки")
    ws.sheet_properties.tabColor = "7030A0"
    ws["A1"] = "Остатки и недельное покрытие"
    ws["A1"].font = TITLE
    snap = db.latest(conn, "stocks_wb")
    ws["A2"] = (f"Снимок WB: {snap or 'нет данных'}" if snap
                else "Остатков WB нет — загрузите")
    ws["A2"].font = SUB
    _hdr(ws, 4, ["Артикул", "Остаток", "Расход, шт/нед",
                 "Покрытие, недель", "Статус"], [24, 12, 16, 16, 26])
    r = 5
    for a, d in sorted(calc.cover_weeks(conn).items()):
        w = d["weeks"]
        if d.get("no_data"):
            status = "нет данных об остатке"
        elif d["per_week"] <= 0:
            status = "продаж нет"
        elif d["stock"] == 0:
            status = "товара нет"
        elif w is not None and w < 2:
            status = "заказывать срочно"
        elif w is not None and w < C.ALERT_COVER_WEEKS:
            status = "заказывать"
        else:
            status = "хватает"
        vals = [a, d["stock"], d["per_week"], w, status]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BDR
            if i == 2:
                c.number_format = NUM
        if status in ("товара нет", "заказывать срочно"):
            for i in range(1, 6):
                ws.cell(row=r, column=i).fill = ALERT_FILL
        elif status in ("заказывать",):
            for i in range(1, 6):
                ws.cell(row=r, column=i).fill = WARN_FILL
        r += 1
    ws.freeze_panes = "A5"

    # ── Лист «Заказы» ──
    ws = wb.create_sheet("Заказы")
    ws.sheet_properties.tabColor = "00B050"
    ws["A1"] = "Неотправленные заказы"
    ws["A1"].font = TITLE
    import sources.orders as orders_src
    snap = db.latest(conn, "orders")
    items = orders_src.with_timer(conn, snap)
    ws["A2"] = (f"Снимок {snap}. Просрочено {sum(1 for x in items if x['overdue'])}"
                f" из {len(items)}" if items else
                "Заказов нет — выполните: python run.py orders")
    ws["A2"].font = SUB
    _hdr(ws, 4, ["Площадка", "Срок отгрузки", "Таймер", "Склад",
                 "Номер задания", "Номер заказа", "Артикул", "Кол-во",
                 "Штрихкод", "Статус"],
         [13, 18, 22, 22, 20, 30, 22, 8, 20, 22])
    r = 5
    for x in items:
        fill = None
        if x["overdue"]:
            fill = ALERT_FILL
        elif x["hours"] < C.ORDER_WARN_HOURS:
            fill = ALERT_FILL
        elif x["hours"] < C.ORDER_Soon_HOURS:
            fill = WARN_FILL
        vals = [x["marketplace"],
                (x["deadline"] or "")[:16].replace("T", " "),
                x["timer"], x["warehouse"], x["order_id"], x["srid"],
                x["article"], x["qty"], str(x["barcode"]), x["status"]]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BDR
            if fill:
                c.fill = fill
            if i == 9:            # штрихкод как текст: иначе теряется ноль
                c.number_format = "@"
        r += 1
    ws.freeze_panes = "A5"

    # ── Лист «Просроченные» ──
    ws = wb.create_sheet("Просроченные")
    ws.sheet_properties.tabColor = "FF0000"
    late = [x for x in items if x["overdue"]]
    ws["A1"] = "Просроченные заказы"
    ws["A1"].font = TITLE
    ws["A2"] = (f"Просрочено {len(late)}; каждый час просрочки — риск штрафа"
                if late else "Просроченных заказов нет")
    ws["A2"].font = SUB
    _hdr(ws, 4, ["Площадка", "На сколько просрочено", "Склад", "Артикул",
                 "Кол-во", "Номер заказа", "Статус", "Срок отгрузки"],
         [13, 24, 22, 22, 8, 30, 22, 18])
    r = 5
    for x in late:
        vals = [x["marketplace"], x["timer"], x["warehouse"], x["article"],
                x["qty"], x["order_id"], x["status"],
                (x["deadline"] or "")[:16].replace("T", " ")]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.border, c.fill = BDR, ALERT_FILL
        r += 1
    ws.freeze_panes = "A5"

    # ── Лист «Штрафы» ──
    ws = wb.create_sheet("Штрафы")
    ws.sheet_properties.tabColor = "BF8F00"
    pen = calc.penalties(conn, days=30)
    ws["A1"] = "Штрафы и удержания WB за 30 дней"
    ws["A1"].font = TITLE
    ws["A2"] = (f"{pen['count']} удержаний, к удержанию {pen['due']:,.0f} ₽"
                .replace(",", " ") if pen["count"] else
                "Нет данных — выполните: python run.py penalties")
    ws["A2"].font = SUB
    r = 4
    ws.cell(row=r, column=1, value="По видам").font = H2
    r += 1
    _hdr(ws, r, ["Вид", "Количество", "К удержанию, ₽"], [34, 14, 18])
    r += 1
    for k, v in pen["by_kind"].items():
        for i, val in enumerate((k, v["count"], v["due"]), 1):
            c = ws.cell(row=r, column=i, value=val)
            c.border = BDR
            if i == 3:
                c.number_format = MONEY
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="По артикулам").font = H2
    r += 1
    _hdr(ws, r, ["Артикул", "Количество", "К удержанию, ₽"], None)
    r += 1
    for a, v in list(pen["by_article"].items())[:40]:
        fill = WARN_FILL if v["due"] >= C.PENALTY_WARN_SUM else None
        for i, val in enumerate((a, v["count"], v["due"]), 1):
            c = ws.cell(row=r, column=i, value=val)
            c.border = BDR
            if fill:
                c.fill = fill
            if i == 3:
                c.number_format = MONEY
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="Последние удержания").font = H2
    r += 1
    _hdr(ws, r, ["Дата", "Вид", "Артикул", "Сумма, ₽", "К удержанию, ₽",
                 "Подробности"], [12, 26, 22, 14, 16, 70])
    r += 1
    for x in sorted(pen["rows"], key=lambda z: str(z["day"]), reverse=True)[:100]:
        vals = [x["day"], x["kind"], x["article"] or "(нет артикула)",
                x["amount"], x["due"], x["details"]]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BDR
            if i in (4, 5):
                c.number_format = MONEY
        r += 1

    # ── Лист «Заказ ткани» ──
    ws = wb.create_sheet("Заказ ткани")
    ws.sheet_properties.tabColor = "7030A0"
    fo = calc.fabric_order(conn)
    pr = fo["params"]
    ws["A1"] = f"Заказ ткани — {pr['name']}"
    ws["A1"].font = TITLE
    ws["A2"] = (f"Метраж {pr['meters_per_item']} м на изделие · потери "
                f"{pr['waste_pct']}% · страховой запас {pr['stock_weeks']} нед "
                f"· поставка {pr['lead_weeks']} нед")
    ws["A2"].font = SUB
    ws["A3"] = (f"Цена за метр: {pr['price']:,.0f} ₽".replace(",", " ")
                if fo["price_set"] else
                "Цена за метр НЕ задана — сумма не считается. "
                "Задайте: python run.py fabric --price=450")
    ws["A3"].font = Font(bold=True, color="C00000")

    r = 5
    ws.cell(row=r, column=1, value="Как считается").font = H2
    r += 1
    for line in (f"Изделий = прогноз на {C.FORECAST_MONTHS} мес. "
                 f"(по полным месяцам, с сезонным коэффициентом) "
                 f"+ средний расход × ({pr['stock_weeks']} нед запаса "
                 f"+ {pr['lead_weeks']} нед поставки)",
                 f"Метров = Изделий × {pr['meters_per_item']} м "
                 f"× (1 + {pr['waste_pct']}/100)",
                 "Сумма = Метров × цена за погонный метр"):
        ws.cell(row=r, column=1, value=line).font = Font(italic=True, size=10)
        r += 1
    r += 1

    _hdr(ws, r, ["Артикул", "Прогноз, шт", "Запас на срок, шт",
                 "К пошиву, шт", "Метров", "Сумма, ₽"],
         [24, 14, 16, 14, 12, 16])
    r += 1
    for a, d in sorted(fo["by_article"].items(),
                       key=lambda kv: -kv[1]["meters"]):
        vals = [a, d["forecast"], d["reserve"], d["items"], d["meters"],
                d["amount"] if fo["price_set"] else "—"]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.border = BDR
            if i in (2, 3, 4):
                c.number_format = NUM
            elif i == 5:
                c.number_format = "#,##0.0"
            elif i == 6 and fo["price_set"]:
                c.number_format = MONEY
        r += 1

    t = fo["totals"]
    vals = ["ИТОГО", t["forecast"], "", t["items"], t["meters"],
            t["amount"] if fo["price_set"] else "—"]
    for i, v in enumerate(vals, 1):
        c = ws.cell(row=r, column=i, value=v)
        c.border, c.font, c.fill = BDR, TOT_F, TOT_FILL
        if i in (2, 4):
            c.number_format = NUM
        elif i == 5:
            c.number_format = "#,##0.0"
        elif i == 6 and fo["price_set"]:
            c.number_format = MONEY
    ws.freeze_panes = "A5"

    # ── Лист «Методика» ──
    ws = wb.create_sheet("Методика")
    ws.sheet_properties.tabColor = "808080"
    ws.column_dimensions["A"].width = 110
    lines = ["Как считаем", "",
             "1. Продажа = выкупленный товар (WB buyoutsCount, Ozon qty_sold).",
             "2. Заказы в пути и отмены не считаются продажей.",
             f"3. Возвраты: последние {C.RETURN_WINDOW_DAYS} дней — факт из API; "
             "более ранние — оценка по доле возвратов артикула за это окно.",
             f"4. Детализация по размерам доступна за {C.SIZE_WINDOW_DAYS} дней — "
             "ограничение площадки, не программы.",
             "5. Если месяц отдаёт аномальное число строк или дубликаты — "
             "месяц помечен «данные битые» и в расчётах не участвует.",
             "6. Прогноз = среднее последних полных месяцев × сезонный "
             "коэффициент месяца.",
             "7. Заказ ткани = прогноз + запас на "
             f"{C.STOCK_WEEKS + C.LEAD_WEEKS} недель, × метраж на изделие, "
             f"+ потери {C.WASTE_PCT}%.",
             "8. Все эти правила заданы в одном месте программы (calc.py).",
             "",
             "Заказы и просрочка",
             "9. Просроченным считается заказ, у которого прошёл срок отгрузки,",
             "   а отгрузки не было. Отгруженные заказы в отчёт не попадают.",
             "10. Срок у Ozon — из поля «отгрузка без просрочки»",
             "    (shipment_date_without_delay): после него площадка считает",
             "    просрочку и штраф.",
             f"11. Срок у WB API не отдаёт, поэтому считается как время заказа",
             f"    + {C.WB_SLA_HOURS} ч (норматив WB_SLA_HOURS в config.py).",
             "",
             "Штрафы",
             "12. Учитываются три источника WB: занижение габаритов, подмены и",
             "    неверные вложения, отсутствие маркировки.",
             "13. Удержания «подмены/вложение» WB не привязывает к заказу —",
             "    только к артикулу. В строках заказов их не показываем.",
             "14. Сумма «к удержанию» = сумма удержания минус сторно.",
             "",
             "Заказ ткани",
             "15. Изделий = прогноз на 6 месяцев + средний расход на срок",
             "    (страховой запас + поставка ткани).",
             "16. Метров = Изделий × метраж на изделие × (1 + потери/100).",
             "17. Сумма = Метров × цена за погонный метр.",
             "18. Метраж, цена, потери и сроки задаются командой",
             "    python run.py fabric --price=450 --mpi=2.5 --waste=10",
             "    --stock=4 --lead=8 и хранятся в базе, не в коде.",
             "19. Если цена не задана, сумма не считается — вместо неё",
             "    стоит прочерк и подсказка, а не ноль."]
    if bad:
        lines += ["", "Месяцы с подозрительными данными:"] + [
            f"  {m}: {n}" for m, n in bad.items()]
    for i, t in enumerate(lines, 1):
        c = ws.cell(row=i, column=1, value=t)
        c.font = H2 if i == 1 else Font(size=10)
    wb.save(out)
    return str(out)
