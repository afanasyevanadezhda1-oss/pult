"""Все заказы Wildberries и Ozon за период: снимок выгрузки."""
from __future__ import annotations

from datetime import date

import streamlit as st

import ui

st.title("Заказы")

data = ui.load_orders_all()
items = data["items"]

if not data["snapshot"]:
    ui.no_data("Заказы ещё не загружались — таблица пуста.",
               "py run.py orders-all")
    st.stop()

if not items:
    ui.no_data("В снимке нет заказов за период.",
               "py run.py orders-all --refresh")
    st.stop()

st.caption(
    f"Снимок {ui.ago(data['snapshot'])}. Все заказы за период: отправленные, "
    "отменённые и брак. Обновить всё разом: `py run.py all`.")

n_wb = sum(1 for x in items if x["marketplace"] == "Wildberries")
pen_wb = sum(abs(x["wb_penalty"] or 0) for x in items)
pen_oz = sum(abs(x["ozon_penalty"] or 0) for x in items)
diff = sum(1 for x in items if x["diff_city"] == "ДА")

ui.metrics([
    ("Всего заказов", ui.num(len(items))),
    ("— Wildberries", ui.num(n_wb)),
    ("— Ozon", ui.num(len(items) - n_wb)),
    ("Разные города", ui.num(diff),
     "Город склада продавца и пункт отгрузки не совпадают"),
    ("Штрафы WB", ui.money(pen_wb), "По заказам снимка"),
    ("Штрафы Ozon", ui.money(pen_oz), "По заказам снимка"),
])

# ─── фильтры ───
c1, c2, c3, c4, c5 = st.columns([1.2, 1.8, 1.6, 2, 2])
with c1:
    mkts = st.multiselect("Площадка", ["Wildberries", "Ozon"],
                          default=["Wildberries", "Ozon"])
with c2:
    sts = sorted({x["status"] for x in items if x["status"]})
    st_filter = st.multiselect("Статус", sts, placeholder="любой")
with c3:
    whs = sorted({x["warehouse"] for x in items if x["warehouse"]})
    wh_filter = st.multiselect("Склад", whs, placeholder="любой")
with c4:
    dmin = min(x["created_at"] for x in items if x["created_at"])
    dmax = max(x["created_at"] for x in items if x["created_at"])
    rng = st.date_input(
        "Период",
        value=(date.fromisoformat(dmin[:10]), date.fromisoformat(dmax[:10])))
with c5:
    q = st.text_input("Поиск", placeholder="номер заказа, штрихкод, артикул")

sel = items
if mkts:
    sel = [x for x in sel if x["marketplace"] in mkts]
if st_filter:
    sel = [x for x in sel if x["status"] in st_filter]
if wh_filter:
    sel = [x for x in sel if x["warehouse"] in wh_filter]
if isinstance(rng, tuple) and len(rng) == 2:
    a, b = rng[0].isoformat(), rng[1].isoformat()
    sel = [x for x in sel
           if x["created_at"] and a <= x["created_at"][:10] <= b]
if q:
    ql = q.lower()
    keys = ("order_num", "task_id", "barcode", "article", "wb_article",
            "supply", "sticker")
    sel = [x for x in sel
           if any(ql in str(x[k] or "").lower() for k in keys)]


def to_rows(seq):
    return [{
        "Площадка": x["marketplace"],
        "Дата": ui.dt(x["created_at"]),
        "Номер заказа": x["order_num"],
        "Задание": x["task_id"],
        "Поставка": x["supply"],
        "Стикер": x["sticker"],
        "Склад": x["warehouse"],
        "Город склада": x["city"],
        "Пункт отгрузки": x["ship_point"],
        "Разные города": x["diff_city"],
        "Статус": x["status"],
        "Артикул": x["article"],
        "Артикул WB": x["wb_article"],
        "Штрихкод": x["barcode"],
        "Штраф WB, ₽": x["wb_penalty"] or "",
        "Причина штрафа WB": x["penalty_reason"],
        "Штраф Ozon, ₽": x["ozon_penalty"] or "",
    } for x in seq]


if not sel:
    st.info("По выбранным фильтрам ничего не нашлось.")
else:
    st.dataframe(to_rows(sel), hide_index=True, width="stretch", height=620,
                 alt="Все заказы WB и Ozon")
    st.caption(f"Показано {ui.num(len(sel))} из {ui.num(len(items))} строк снимка.")