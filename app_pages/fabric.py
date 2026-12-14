"""Заказ ткани: параметры вводятся здесь и сохраняются в базе."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import calc
import config as C
import ui

st.title("Заказ ткани")

data = ui.load_fabric()
pr = data["params"]
saved = ui.load_settings()

if not data["by_article"]:
    ui.no_data("Нет продаж за полные месяцы — прогноз построить не из чего, "
               "поэтому заказ ткани не считается.",
               "py run.py wb 2025-12 2026-11")
    st.stop()

st.markdown(
    "Изделий = прогноз на "
    f"{C.FORECAST_MONTHS} мес. + средний расход × (страховой запас + поставка)\n\n"
    "Метров = Изделий × метраж на изделие × (1 + потери / 100)\n\n"
    "Сумма = Метров × цена за погонный метр"
)
st.caption(f"База прогноза: {', '.join(data['base_months'])}. "
           "Неполные месяцы в неё не попадают.")

st.divider()

# ── форма параметров ──
with st.form("fabric"):
    st.subheader("Параметры")
    f1, f2, f3 = st.columns(3)
    with f1:
        name = st.text_input("Название ткани", value=pr["name"])
        price = st.number_input("Цена за метр, ₽", min_value=0.0,
                                value=float(pr["price"]), step=10.0,
                                help="0 — сумма считаться не будет")
    with f2:
        mpi = st.number_input("Метража на изделие, м", min_value=0.1,
                              value=float(pr["meters_per_item"]), step=0.1,
                              format="%.2f")
        waste = st.number_input("Потери при раскрое, %", min_value=0.0,
                                max_value=100.0, value=float(pr["waste_pct"]),
                                step=1.0)
    with f3:
        stock = st.number_input("Страховой запас, недель", min_value=0,
                                value=int(pr["stock_weeks"]), step=1)
        lead = st.number_input("Срок поставки, недель", min_value=0,
                               value=int(pr["lead_weeks"]), step=1)
    submitted = st.form_submit_button("Пересчитать", icon=":material/calculate:",
                                      type="primary")

if submitted:
    ui.save_setting("fabric.name", name)
    ui.save_setting("fabric.price", price)
    ui.save_setting("fabric.mpi", mpi)
    ui.save_setting("fabric.waste_pct", waste)
    ui.save_setting("fabric.stock_weeks", stock)
    ui.save_setting("fabric.lead_weeks", lead)
    st.rerun()

if not data["price_set"]:
    st.warning("Цена за метр не задана — сумма заказа не считается. "
               "Введите её выше, чтобы увидеть сумму в рублях.")

# ── итоги ──
t = data["totals"]
with st.container(horizontal=True):
    st.metric("К пошиву", ui.num(t["items"]) + " шт", border=True)
    st.metric("Нужно ткани", ui.num(t["meters"], 1) + " м", border=True)
    st.metric("Сумма заказа",
              ui.money(t["amount"]) if data["price_set"] else "цена не задана",
              border=True)

st.divider()
st.subheader("По артикулам")

rows = []
for a, d in data["by_article"].items():
    rows.append({
        "Артикул": a,
        "Прогноз, шт": d["forecast"],
        "Запас на срок, шт": d["reserve"],
        "К пошиву, шт": d["items"],
        "Метров": d["meters"],
        "Сумма, ₽": d["amount"] if data["price_set"] else None,
    })
df = pd.DataFrame(rows).sort_values("Метров", ascending=False)

st.dataframe(
    df, hide_index=True, width="stretch",
    alt="Заказ ткани по артикулам",
    column_config={
        "Метров": st.column_config.NumberColumn("Метров", format="%.1f"),
        "Сумма, ₽": st.column_config.NumberColumn(
            "Сумма, ₽", format="localized"),
    },
)

if not data["price_set"]:
    st.caption("Вместо суммы — прочерк: без цены денег не бывает, "
               "а показывать ноль было бы неверно.")

if saved:
    with st.expander("Сохранённые настройки"):
        for k, v in sorted(saved.items()):
            st.text(f"{k} = {v}")
