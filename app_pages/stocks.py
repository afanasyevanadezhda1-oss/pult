"""Остатки: общее по площадкам, разбивка по складам и размерам."""
from __future__ import annotations

import pandas as pd
import streamlit as st

import config as C
import db
import ui

st.title("Остатки")

cover = ui.load_cover()
by_wh = ui.load_warehouse_stocks()
kinds = ui.load_stock_kinds()
stock_sizes = ui.load_stocks_by_size()

snap_wb, snap_oz = None, None
conn = db.connect()
try:
    snap_wb = db.latest(conn, "stocks_wb")
    snap_oz = db.latest(conn, "stocks_ozon")
finally:
    conn.close()

if not cover:
    ui.no_data(
        "Нет данных об остатках. Покрытие и дефицит без остатков считать "
        "нечего.",
        "py run.py wb-fbs\npy run.py ozon-stocks")
    st.stop()


def qty(key: str) -> int:
    return int((kinds.get(key) or {}).get("qty") or 0)


# ── общее по площадкам и их складам ──
wb_own = qty("wb_seller")        # свои склады, отгрузка FBS
wb_mp = qty("wb_wb")             # склады маркетплейса, FBW
oz_own = qty("ozon_fbs")         # свои склады Ozon
oz_mp = qty("ozon_fbo")          # склады Ozon, FBO

with st.container(horizontal=True):
    st.metric("Всего на WB", ui.num(wb_own + wb_mp), border=True)
    st.metric("— свои склады", ui.num(wb_own), border=True)
    st.metric("— склады WB", ui.num(wb_mp), border=True)
    st.metric("Всего на Ozon", ui.num(oz_own + oz_mp), border=True)
    st.metric("— свои склады", ui.num(oz_own), border=True)
    st.metric("— склады Ozon", ui.num(oz_mp), border=True)
    st.metric("Всего", ui.num(wb_own + wb_mp + oz_own + oz_mp), border=True)

missing = []
if not wb_mp:
    missing.append("склады WB (FBW)")
if not oz_own:
    missing.append("свои склады Ozon (FBS)")
if missing:
    st.info("Нет данных: " + ", ".join(missing)
            + ". Показано то, что удалось прочитать; ноль здесь значит "
              "«не загружено», а не «пусто».")

st.caption(
    f"Свои склады WB: снимок {ui.dt(snap_wb) or 'нет данных'}. "
    f"Склады Ozon: снимок {ui.dt(snap_oz) or 'нет данных'}. "
    f"Артикулов: {ui.num(len(cover))}.")

tab_a, tab_s, tab_w = st.tabs(
    ["По артикулам", "По размерам", "По складам"])

# ── по артикулам: покрытие ──
with tab_a:
    rows = []
    for a, d in cover.items():
        if d.get("no_data"):
            status = "нет данных об остатке"
        elif d["stock"] == 0:
            status = "товара нет"
        elif not d["per_week"]:
            status = "продаж нет"
        elif d["weeks"] is None or d["weeks"] < C.ALERT_COVER_WEEKS:
            status = ("заказывать срочно" if (d["weeks"] or 0) < 1
                      else "заказывать")
        else:
            status = "хватает"
        rows.append({
            "Артикул": a,
            "WB, шт": d["wb"],
            "Ozon, шт": d["ozon"],
            "Всего, шт": d["stock"],
            "Расход, шт/нед": d["per_week"],
            "Покрытие, недель": d["weeks"],
            "Статус": status,
        })

    df = pd.DataFrame(rows)
    counts = df["Статус"].value_counts()

    with st.container(horizontal=True):
        st.metric("Товара нет", ui.num(int(counts.get("товара нет", 0))),
                  border=True)
        st.metric("Заказывать срочно",
                  ui.num(int(counts.get("заказывать срочно", 0))), border=True)
        st.metric("Заказывать", ui.num(int(counts.get("заказывать", 0))),
                  border=True)

    c1, c2 = st.columns([2, 1])
    with c1:
        search = st.text_input("Поиск по артикулу", placeholder="KM-F-001")
    with c2:
        only_problem = st.toggle("Только проблемы", value=True)

    view = df
    if search:
        view = view[view["Артикул"].str.contains(search, case=False, na=False)]
    if only_problem:
        view = view[~view["Статус"].isin(["хватает", "продаж нет"])]

    order = {"товара нет": 0, "заказывать срочно": 1, "заказывать": 2,
             "нет данных об остатке": 3, "продаж нет": 4, "хватает": 5}
    view = view.assign(_o=view["Статус"].map(order)).sort_values(
        ["_o", "Покрытие, недель"], kind="stable").drop(columns="_o")

    st.dataframe(
        view, hide_index=True, width="stretch",
        alt="Остатки и покрытие",
        column_config={
            "Покрытие, недель": st.column_config.NumberColumn(
                "Покрытие, недель", format="%.1f"),
            "Расход, шт/нед": st.column_config.NumberColumn(
                "Расход, шт/нед", format="%.1f"),
        },
    )
    st.caption(
        f"Порог предупреждения — {C.ALERT_COVER_WEEKS} недели. Расход "
        "считается по активным месяцам: новый артикул с двумя месяцами "
        "продаж не получает заниженный расход. Остаток — сумма всех "
        "складов WB и Ozon.")

# ── по размерам ──
with tab_s:
    if not stock_sizes:
        ui.no_data("Разбивки по размерам нет — размер приходит вместе с "
                   "остатком площадки.", "py run.py wb-fbs\npy run.py ozon-stocks")
    else:
        c1, c2 = st.columns([2, 1])
        with c1:
            search = st.text_input("Поиск по артикулу или размеру",
                                   placeholder="KM-F-001 или 52")
        with c2:
            only_sizes = st.toggle("Только с остатком", value=False)

        rows = []
        for a, per in stock_sizes.items():
            if search:
                q = search.strip().lower()
                if q not in a.lower() and not any(
                        q in s.lower() for s in per):
                    continue
            for s, n in per.items():
                if only_sizes and n <= 0:
                    continue
                rows.append({"Артикул": a, "Размер": s, "Остаток, шт": n})

        if not rows:
            st.info("По запросу ничего не найдено.")
        else:
            df = pd.DataFrame(rows)

            def sort_key(s):
                try:
                    return (0, float(s))
                except (TypeError, ValueError):
                    return (1, 0.0)

            order = (df.groupby("Артикул")["Остаток, шт"].sum()
                     .sort_values(ascending=False))
            df["__o"] = df["Артикул"].map(order)
            df["__k"] = df["Размер"].map(sort_key)
            df = df.sort_values(["__o", "__k"], ascending=[False, True]
                                ).drop(columns=["__o", "__k"])
            keep = list(dict.fromkeys(df["Артикул"]))[:200]
            df = df[df["Артикул"].isin(keep)].reset_index(drop=True)

            st.dataframe(df, hide_index=True, width="stretch",
                         alt="Остатки по артикулам и размерам")

            nosize = int((df["Размер"] == "—").sum())
            note = ("Размер «—» — баркод не найден в справочнике, размер "
                    "остался неизвестен."
                    if nosize else "Размеры взяты из остатков площадок: "
                    "Ozon — из артикула, WB — из справочника баркодов.")
            if nosize:
                note += f" Без размера строк: {nosize}."
            st.caption(note)

# ── по складам ──
with tab_w:
    if not by_wh:
        ui.no_data(
            "Нет раскладки по складам. Загрузите остатки WB и Ozon.",
            "py run.py wb-fbs\npy run.py ozon-stocks")
    else:
        kind_label = {"wb": "склады WB", "seller": "свои склады",
                      "fbo": "склады Ozon", "fbs": "свои склады"}
        df = pd.DataFrame(by_wh)
        df["Вид склада"] = df["kind"].map(kind_label).fillna(df["kind"])

        c1, c2, c3 = st.columns([1, 1, 2])
        with c1:
            plat = st.multiselect("Площадка", ["WB", "Ozon"],
                                  default=["WB", "Ozon"])
        with c2:
            kinds_sel = st.multiselect(
                "Вид склада", ["свои склады", "склады WB", "склады Ozon"],
                default=["свои склады", "склады WB", "склады Ozon"])
        with c3:
            search = st.text_input("Поиск по артикулу или складу",
                                   placeholder="KM-F-001 или Нск")

        view = df[df["platform"].isin(plat) & df["Вид склада"].isin(kinds_sel)]
        if search:
            m = (view["article"].str.contains(search, case=False, na=False)
                 | view["warehouse"].str.contains(search, case=False, na=False))
            view = view[m]

        by_wh_sum = (view.groupby(["platform", "Вид склада", "warehouse"],
                                  as_index=False)["qty"].sum()
                     .sort_values("qty", ascending=False))

        st.markdown("**Сколько на каждом складе**")
        st.dataframe(
            by_wh_sum.rename(columns={
                "platform": "Площадка", "warehouse": "Склад",
                "qty": "Остаток, шт"}),
            hide_index=True, width="stretch", alt="Итоги по складам")

        st.markdown("**Раскладка по артикулам и размерам**")
        st.dataframe(
            view[["platform", "Вид склада", "warehouse", "article", "size",
                  "qty"]]
            .rename(columns={"platform": "Площадка", "warehouse": "Склад",
                             "article": "Артикул", "size": "Размер",
                             "qty": "Остаток, шт"})
            .sort_values(["Площадка", "Склад", "Артикул", "Размер"]),
            hide_index=True, width="stretch", alt="Остатки по складам")

        st.caption(
            "Свои склады — отгрузка со своего склада (FBS). Склады WB — "
            "товар на складе маркетплейса (FBW). У Ozon так же: склады Ozon "
            "(FBO) и свои склады (FBS).")
