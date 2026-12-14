"""Штрафы и удержания WB."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import config as C
import ui

st.title("Штрафы")

days = st.sidebar.selectbox("Период, дней", [7, 30, 90], index=1,
                            key="pen_days")
pen = ui.load_penalties(days)

if not pen["count"]:
    ui.no_data(
        f"Нет данных о штрафах за {days} дней. Это может значить и то, "
        f"и другое: штрафов не было либо данные не загружались.",
        "py run.py penalties 30")
    st.stop()

with st.container(horizontal=True):
    st.metric("Удержаний", ui.num(pen["count"]), border=True)
    st.metric("Сумма удержаний", ui.money(pen["amount"]), border=True)
    st.metric("К удержанию", ui.money(pen["due"]), border=True)

st.caption("К удержанию = сумма удержания минус сторно. "
           "Источники: занижение габаритов, подмены и неверные вложения, "
           "отсутствие маркировки.")

if pen["due"] >= C.PENALTY_WARN_SUM:
    st.warning(f"Удержаний за {days} дней на {ui.money(pen['due'])} — "
               f"больше порога {ui.money(C.PENALTY_WARN_SUM)}.")

st.divider()

c1, c2 = st.columns(2)

with c1:
    st.subheader("По видам")
    kdf = pd.DataFrame([
        {"Вид": k, "Количество": v["count"], "К удержанию, ₽": v["due"]}
        for k, v in pen["by_kind"].items()
    ])
    st.dataframe(kdf, hide_index=True, width="stretch", alt="Штрафы по видам")

with c2:
    st.subheader("По месяцам")
    mdf = pd.DataFrame([
        {"Месяц": k, "Количество": v["count"], "К удержанию, ₽": v["due"]}
        for k, v in pen["by_month"].items()
    ])
    st.dataframe(mdf, hide_index=True, width="stretch", alt="Штрафы по месяцам")
    if len(mdf) >= 2:
        st.bar_chart(mdf, x="Месяц", y="К удержанию, ₽",
                     alt="Динамика удержаний")

st.divider()
st.subheader("По артикулам")

big = [a for a, v in pen["by_article"].items()
       if v["due"] >= C.PENALTY_WARN_SUM]
if big:
    st.caption(f"Крупные: {', '.join(big[:8])}"
               + (f" и ещё {len(big) - 8}" if len(big) > 8 else ""))

adf = pd.DataFrame([
    {"Артикул": a, "Количество": v["count"], "К удержанию, ₽": v["due"]}
    for a, v in pen["by_article"].items()
]).sort_values("К удержанию, ₽", ascending=False).head(200)

st.dataframe(
    adf, hide_index=True, width="stretch",
    alt="Штрафы по артикулам",
    column_config={
        "К удержанию, ₽": st.column_config.NumberColumn(
            "К удержанию, ₽", format="localized"),
    },
)

with st.expander(f"Последние удержания ({len(pen['rows'])})"):
    rdf = pd.DataFrame([
        {"Дата": r["day"], "Вид": r["kind"],
         "Артикул": r["article"] or "(нет артикула)",
         "Сумма, ₽": r["amount"], "К удержанию, ₽": r["due"],
         "Подробности": r["details"]}
        for r in sorted(pen["rows"], key=lambda z: str(z["day"]), reverse=True)
    ])
    st.dataframe(rdf, hide_index=True, width="stretch",
                 alt="Список удержаний")
