"""Сводка: ключевые цифры и всё, что требует внимания."""
from __future__ import annotations

import streamlit as st

import ui

st.title("Сводка")

months = ui.load_months()
full = months["full"]
sales = ui.load_sales()

if not sales:
    ui.no_data("В базе нет продаж — нечего показывать.",
               "py run.py wb 2025-12 2026-11\npy run.py ozon 2025-12 2026-11")
    st.stop()

last = full[-1] if full else None
qty = revenue = 0
for a, mm in sales.items():
    d = mm.get(last) if last else None
    if d:
        qty += d["wb"] + d["oz"]
        revenue += d["sum"]

orders = ui.load_orders()
late = [x for x in orders["items"] if x["overdue"]]
pen = ui.load_penalties(30)
alerts = ui.load_alerts()
critical = [a for a in alerts if a["level"] == "критично"]

with st.container(horizontal=True):
    st.metric(
        "Продажи за месяц",
        ui.num(qty) + " шт" if last else "нет данных",
        border=True,
        help=f"Последний полный месяц: {last}" if last else "Нет полных месяцев",
    )
    st.metric("Выручка за месяц", ui.money(revenue) if last else "нет данных",
              border=True)
    st.metric("Артикулов с продажами", ui.num(len(sales)), border=True)
    st.metric("Просрочено заказов",
              ui.num(len(late)) if orders["snapshot"] else "не загружены",
              border=True)
    st.metric("Удержания за 30 дней",
              ui.money(pen["due"]) if pen["count"] else "нет данных",
              border=True)

st.divider()

left, right = st.columns([3, 2])

with left:
    st.subheader("Требует внимания")
    if not alerts:
        st.success("Предупреждений нет.")
    else:
        marks = {"критично": ":red[:material/error:]",
                 "внимание": ":orange[:material/warning:]",
                 "информация": ":blue[:material/info:]"}
        for a in alerts[:40]:
            with st.container(border=True):
                c1, c2 = st.columns([4, 1])
                with c1:
                    st.markdown(f"{marks.get(a['level'], '')} **{a['article']}** "
                                f"— {a['text']}")
                    if a.get("action"):
                        st.caption(f"Что делать: {a['action']}")
                with c2:
                    st.caption(a["level"])
        if len(alerts) > 40:
            st.caption(f"Показаны первые 40 из {len(alerts)}. "
                       "Полный список — в Excel-отчёте.")

with right:
    st.subheader("Полнота месяцев")
    comp = months["completeness"]
    rows = []
    for m in months["present"][-12:]:
        c = comp.get(m, {})
        rows.append({
            "Месяц": m,
            "Данные до": c.get("last_day", "—"),
            "Полный": "да" if m in full else "нет",
        })
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch",
                     alt="Полнота месяцев")
        st.caption("Неполный месяц не участвует в сравнениях и прогнозе — "
                   "иначе он занижает цифры.")

    if late:
        st.subheader("Просрочено")
        for x in late[:6]:
            st.markdown(f":red[**{x['marketplace']}** {x['order_id']}] "
                        f"— {x['timer']}")
        if len(late) > 6:
            st.caption(f"и ещё {len(late) - 6}. Подробности — на странице «Заказы».")
