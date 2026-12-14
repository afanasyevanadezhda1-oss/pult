"""Неотправленные заказы и просрочка."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import config as C
import ui

st.title("Заказы")

data = ui.load_orders()
items = data["items"]

if not data["snapshot"]:
    ui.no_data("Заказы не загружались — просрочку показать неоткуда.",
               "py run.py orders")
    st.stop()

import sources.orders as orders_src
age = orders_src.snapshot_age(None, data["snapshot"])
if age["stale"]:
    st.warning(
        f"Снимок от {ui.dt(age['snapshot'])} — ему уже {ui.num(age['hours'])} ч. "
        "Показано состояние на момент снимка; заказы могли быть отгружены "
        "после него. Для актуального состояния: python run.py orders")
else:
    st.caption(f"Снимок свежий: {ui.dt(age['snapshot'])}.")

late = [x for x in items if x["overdue"]]
soon = [x for x in items if 0 <= x["hours"] < C.ORDER_WARN_HOURS]
today = [x for x in items if C.ORDER_WARN_HOURS <= x["hours"] < C.ORDER_Soon_HOURS]

with st.container(horizontal=True):
    st.metric("Неотправленных", ui.num(len(items)), border=True)
    st.metric("Просрочено", ui.num(len(late)), border=True)
    st.metric(f"Меньше {C.ORDER_WARN_HOURS} ч", ui.num(len(soon)), border=True)
    st.metric(f"До конца дня", ui.num(len(today)), border=True)

st.caption(f"Снимок {ui.dt(data['snapshot'])}. "
           f"Срок у Ozon — «отгрузка без просрочки». У WB API срок не отдаёт, "
           f"поэтому он считается как время заказа + {C.WB_SLA_HOURS} ч — "
           f"это норматив, а не данные площадки.")

if not items:
    st.success("Неотправленных заказов нет.")
    st.stop()


def to_rows(seq):
    return [{
        "Площадка": x["marketplace"],
        "Таймер": x["timer"],
        "Склад": x["warehouse"],
        "Номер задания": x["order_id"],
        "Номер заказа": x["srid"],
        "Артикул": x["article"],
        "Кол-во": x["qty"],
        "Штрихкод": str(x["barcode"]),
        "Статус": x["status"],
        "Срок": ui.dt(x["deadline"]),
    } for x in seq]


tab_late, tab_soon, tab_all = st.tabs(
    [f"Просрочено ({len(late)})",
     f"Срочно ({len(soon) + len(today)})",
     f"Все ({len(items)})"])

with tab_late:
    if late:
        st.dataframe(to_rows(late), hide_index=True, width="stretch",
                     alt="Просроченные заказы")
        st.caption("Каждый час просрочки — риск штрафа площадки.")
    else:
        st.success("Просроченных заказов нет.")

with tab_soon:
    seq = sorted(soon + today, key=lambda x: x["minutes"])
    if seq:
        st.dataframe(to_rows(seq), hide_index=True, width="stretch",
                     alt="Заказы с малым сроком")
    else:
        st.success("Заказов с малым сроком нет.")

with tab_all:
    st.dataframe(to_rows(items), hide_index=True, width="stretch",
                 alt="Все неотправленные заказы")

st.caption(
    "Отгруженные заказы сюда не попадают. Удержания «подмены/вложение» WB не "
    "привязывает к заказу — только к артикулу, поэтому их нет в этой таблице, "
    "они на странице «Штрафы».")
