"""Баркоды из Google-таблицы: 4 листа, каждый — своя вкладка.

Таблица не переделывается: листы показываются как есть, со своими
заголовками и своим порядком столбцов.
"""
from __future__ import annotations

import pandas as pd
import streamlit as st

import config as C
import ui
from sources import gsheets

st.title("Баркоды")

# Листы показываем в этом порядке; остальные из таблицы сюда не берём.
WANTED = ["Себес", "Баркоды 09.07.25", "Баркоды", "Киргизия"]

def unique_columns(head: list) -> list:
    """Повторяющиеся названия столбцов (в листах «Баркод» дважды) pandas
    не принимает. Помечаем копии номером — только для показа, в таблице
    названия остаются как есть."""
    seen, out = {}, []
    for h in head:
        name = str(h).strip() or "—"
        if name in seen:
            seen[name] += 1
            out.append(f"{name} ({seen[name]})")
        else:
            seen[name] = 1
            out.append(name)
    return out


@st.cache_data(ttl="10m", show_spinner=False)
def load_sheets() -> dict:
    """Прочитать таблицу один раз на 10 минут.

    Без этого каждое открытие страницы заново тянуло все листы — 23 секунды
    на скрипт Google. В облаке файловый кэш не переживает перезапуск, а этот
    живёт, пока работает приложение.
    """
    return gsheets.fetch()


with st.spinner("Читаю таблицу. Первый раз это занимает около полуминуты, "
                "потом страница открывается сразу."):
    data = load_sheets()

if not data["ok"]:
    st.error(data["reason"])
    if data["stale"]:
        st.caption(f"Ниже — прошлое удачное чтение: {ui.dt(data['updated'])}.")
    st.stop()

if data.get("from_cache"):
    st.caption(f"Из кэша, снимок {ui.dt(data['updated'])}.")
else:
    st.caption(f"Прочитано {ui.dt(data['updated'])}.")

sheets = data["sheets"]
missing = [n for n in WANTED if n not in sheets]
present = [n for n in WANTED if n in sheets]

if missing:
    st.warning("В таблице нет листов: " + ", ".join(f"«{m}»" for m in missing)
               + ". Показаны те, что нашлись.")

if not present:
    ui.no_data(
        "Ни одного нужного листа в таблице нет. Проверьте названия: "
        "Себес, Баркоды 09.07.25, Баркоды, Киргизия.",
        None)
    st.stop()

# ── сводка ──
counts = {}
for name in present:
    head, body = gsheets.as_table(sheets[name])
    counts[name] = len(body)

with st.container(horizontal=True):
    for name in present:
        st.metric(name, ui.num(counts[name]), border=True)

tabs = st.tabs(present)

for tab, name in zip(tabs, present):
    with tab:
        head, body = gsheets.as_table(sheets[name])
        if not head:
            st.info(f"Лист «{name}» пуст.")
            continue

        df = pd.DataFrame(body, columns=unique_columns(head))

        search = st.text_input("Поиск", placeholder="артикул, баркод, цвет",
                               key=f"s_{name}")

        view = df
        if search:
            mask = df.astype(str).apply(
                lambda c: c.str.contains(search, case=False, na=False)
            ).any(axis=1)
            view = view[mask]
            st.caption(f"Найдено строк: {ui.num(len(view))} из {ui.num(len(df))}")

        st.dataframe(view, hide_index=True, width="stretch",
                     alt=f"Баркоды — {name}", height=620)

        st.caption(f"Лист «{name}» таблицы. [" + "Открыть в Google" + "]("
                   + C.GSHEET_EDIT + ")")
