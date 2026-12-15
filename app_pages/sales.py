"""Продажи: по артикулам и месяцам, с разворотом по размерам."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import calc
import ui

st.title("Продажи")

months = ui.load_months()
sales = ui.load_sales()

if not sales:
    ui.no_data("В базе нет продаж — нечего показывать.",
               "py run.py wb 2025-12 2026-11\npy run.py ozon 2025-12 2026-11")
    st.stop()

present = months["present"]
full = set(months["full"])
comp = months["completeness"]

sizes = ui.load_sales_by_size()

c1, c2, c3 = st.columns([2, 2, 1])
with c1:
    only_full = st.toggle(
        "Только полные месяцы", value=True,
        help="Неполный месяц занижает цифры: данные пришли не за весь период.")
with c2:
    search = st.text_input("Поиск по артикулу", placeholder="например, KM-F-001",
                           label_visibility="visible")
with c3:
    top_n = st.number_input("Строк", min_value=10, max_value=1000, value=200,
                            step=10)

by_size = st.toggle("Разбить по размерам", value=False,
                    help="Свернуто — одно строка на артикул. Развёрнуто — "
                         "строка на каждый размер артикула.")

used = [m for m in present if (not only_full or m in full)]
if not used:
    ui.no_data("Нет полных месяцев — включите «Только полные месяцы» или "
               "дознагрузите данные.")
    st.stop()

# ── свёрнуто: артикул × месяц ──
if not by_size:
    rows = []
    for a, mm in sales.items():
        if search and search.strip().lower() not in a.lower():
            continue
        row = {"Артикул": a}
        total = 0
        revenue = 0.0
        for m in used:
            d = mm.get(m)
            v = (d["wb"] + d["oz"]) if d else 0
            row[m] = v
            total += v
            revenue += d["sum"] if d else 0.0
        row["Итого, шт"] = total
        row["Выручка, ₽"] = round(revenue)
        rows.append(row)

    if not rows:
        st.info("По запросу ничего не найдено.")
        st.stop()

    df = pd.DataFrame(rows).sort_values("Итого, шт", ascending=False)
    mask = df["Артикул"] == calc.NO_ARTICLE
    df = pd.concat([df[~mask], df[mask]]).head(int(top_n))

    st.subheader("По артикулам")
    st.dataframe(
        df, hide_index=True, width="stretch",
        alt="Продажи по артикулам и месяцам",
        column_config={
            "Выручка, ₽": st.column_config.NumberColumn(
                "Выручка, ₽", format="localized"),
        },
    )
    st.caption("Продажа = выкупленный товар. Заказы в пути и отмены не "
               "считаются. Возвраты учтены по доле за 90 дней.")

# ── развёрнуто: артикул × размер ──
else:
    items = sizes["items"]
    if not items:
        ui.no_data("Разбивки по размерам в базе нет — дознагрузите продажи.",
                   "py run.py wb 2025-12 2026-11\npy run.py ozon 2025-12 2026-11")
        st.stop()

    rows = []
    for a, per in items.items():
        if search and search.strip().lower() not in a.lower():
            continue
        for s, d in per.items():
            rows.append({"Артикул": a, "Размер": s,
                         "Артикул Ozon": calc.ozon_article(a, s),
                         "Ozon, шт": d["ozon"], "WB, шт": d["wb"],
                         "Всего, шт": d["ozon"] + d["wb"]})

    if not rows:
        st.info("По запросу ничего не найдено.")
        st.stop()

    df = pd.DataFrame(rows)

    def sort_key(s):
        """Размеры по возрастанию, «—» в конце."""
        try:
            return (0, float(s))
        except (TypeError, ValueError):
            return (1, 0.0)

    df = df[["Артикул", "Размер", "Артикул Ozon",
             "Ozon, шт", "WB, шт", "Всего, шт"]]
    df = df.assign(_k=df["Размер"].map(sort_key)).sort_values(
        ["Артикул", "_k", "Всего, шт"], ascending=[True, True, False]
    ).drop(columns="_k")

    # артикулы по убыванию общего объёма, внутри — размеры
    order = (df.groupby("Артикул")["Всего, шт"].sum()
             .sort_values(ascending=False))
    df["__o"] = df["Артикул"].map(order)
    df = df.sort_values(["__o", "Размер"], ascending=[False, True]
                        ).drop(columns="__o")

    # сворачиваем до top_n артикулов целиком, чтобы размеры не обрезались
    keep = list(dict.fromkeys(df["Артикул"]))[:int(top_n)]
    df = df[df["Артикул"].isin(keep)].reset_index(drop=True)

    st.subheader("По размерам")
    st.dataframe(df, hide_index=True, width="stretch",
                 alt="Продажи по артикулам и размерам",
                 column_config={
                     "Размер": st.column_config.TextColumn("Размер"),
                     "Артикул Ozon": st.column_config.TextColumn(
                         "Артикул Ozon", help="Артикул с размером через "
                         "подчёркивание — как в карточке Ozon"),
                 })

    note = []
    if sizes["ozon_months"]:
        note.append(f"Ozon — {sizes['ozon_months'][0]} … "
                    f"{sizes['ozon_months'][-1]}")
    if sizes["wb_period"]:
        note.append(f"WB — размерная сетка за 90 дней, снимок "
                    f"{sizes['wb_period']}")
    st.caption("Продажи по размерам. Источники разные, поэтому периоды "
               "разные: " + "; ".join(note) + ". Размер Ozon берётся из "
               "артикула, размер WB — из справочника баркодов.")

st.divider()
st.subheader("По месяцам")

totals = []
for m in present:
    q = 0
    rev = 0.0
    for mm in sales.values():
        d = mm.get(m)
        if d:
            q += d["wb"] + d["oz"]
            rev += d["sum"]
    totals.append({"Месяц": m + ("" if m in full else " (неполн.)"),
                   "Продажи, шт": q, "Выручка, ₽": round(rev)})
mdf = pd.DataFrame(totals)

col1, col2 = st.columns(2)
with col1:
    st.bar_chart(mdf, x="Месяц", y="Продажи, шт",
                 alt="Продажи по месяцам")
with col2:
    st.bar_chart(mdf, x="Месяц", y="Выручка, ₽",
                 alt="Выручка по месяцам")

st.dataframe(mdf, hide_index=True, width="stretch",
             alt="Итоги по месяцам")

bad = [m for m, c in comp.items() if m in present and m not in full]
if bad:
    st.info("Неполные месяцы: " + ", ".join(
        f"{m} (до {comp[m].get('last_day', '—')})" for m in bad)
        + ". Они показаны, но в сравнениях и прогнозе не участвуют.")
