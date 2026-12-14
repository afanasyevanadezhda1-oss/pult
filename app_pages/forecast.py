"""Прогноз на ближайшие месяцы и сезонность."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import calc
import config as C
import ui

st.title("Прогноз")

fc = ui.load_forecast()
season = ui.load_seasonality()

if not fc:
    ui.no_data("Нет полных месяцев — прогноз построить не из чего.",
               "py run.py wb 2025-12 2026-11")
    st.stop()

horizon = fc["horizon"]
coef = season.get("coef", {})

st.caption(
    f"База — среднее по полным месяцам {', '.join(fc['base_months'])}. "
    f"Горизонт {len(horizon)} мес. с сезонным коэффициентом.")

if not coef:
    st.info("Сезонные коэффициенты не посчитаны: нужно больше полных месяцев. "
            "Пока прогноз идёт по среднему без поправки на сезон.")

# ── итог по месяцам ──
tot = []
for m in horizon:
    s = sum(d["months"].get(m, 0) for d in fc["by_article"].values())
    tot.append({"Месяц": m, "Прогноз, шт": s,
                "Коэффициент": round(coef.get(m[5:7]), 2)
                if coef.get(m[5:7]) else None})
tdf = pd.DataFrame(tot)

col1, col2 = st.columns([3, 2])
with col1:
    st.bar_chart(tdf, x="Месяц", y="Прогноз, шт", alt="Прогноз по месяцам")
with col2:
    st.dataframe(tdf, hide_index=True, width="stretch",
                 alt="Прогноз по месяцам, таблицей")

st.divider()

# ── сезонность ──
if coef:
    st.subheader("Сезонные коэффициенты")
    sdf = pd.DataFrame([{"Месяц": k, "Коэффициент": round(v, 2)}
                        for k, v in sorted(coef.items())])
    st.bar_chart(sdf, x="Месяц", y="Коэффициент", alt="Сезонные коэффициенты")
    st.caption("Коэффициент = продажи месяца / среднемесячные. Ровно 1,00 — "
               "месяц как все. Считается только по полным месяцам.")
    st.divider()

# ── по артикулам ──
c1, c2 = st.columns([2, 1])
with c1:
    search = st.text_input("Поиск по артикулу", placeholder="KM-F-001")
with c2:
    top_n = st.number_input("Строк", min_value=10, max_value=1000, value=100,
                            step=10)

rows = []
for a, d in fc["by_article"].items():
    if search and search.strip().lower() not in a.lower():
        continue
    row = {"Артикул": a, "База, шт/мес": d["base"]}
    for m in horizon:
        row[m] = d["months"].get(m, 0)
    row["Всего"] = sum(d["months"].values())
    rows.append(row)

if not rows:
    st.info("По запросу ничего не найдено.")
    st.stop()

fdf = pd.DataFrame(rows).sort_values("Всего", ascending=False).head(int(top_n))
st.subheader("По артикулам")
st.dataframe(fdf, hide_index=True, width="stretch",
             alt="Прогноз по артикулам")

st.caption(
    f"Прогноз = база × коэффициент месяца. Если коэффициента для месяца нет "
    f"(данных за него ещё не было), берётся 1,0 — месяц не обнуляется. "
    f"Новый артикул считается по месяцам, где были продажи.")
