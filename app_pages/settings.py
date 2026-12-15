"""Состояние базы, доступы и команды обновления."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

import config as C
import ui

st.title("Настройки")

# ── состояние базы ──
st.subheader("Что в базе")
rows = ui.load_db_state()
df = pd.DataFrame(rows)
st.dataframe(df, hide_index=True, width="stretch", alt="Состояние базы")

empty = df[df["Строк"] == 0]["Таблица"].tolist()
if empty:
    st.info("Пустые таблицы: " + ", ".join(empty)
            + ". Команды загрузки — ниже.")

# ── доступы ──
st.subheader("Доступы к площадкам")
st.caption("Токены читаются из secrets.json рядом с программой. "
           "Значения здесь не показываются.")

secrets_path = Path(C.SECRETS)
if not secrets_path.exists():
    # В облаке файла secrets.json нет и быть не должно: площадки туда не
    # ходят, цифры приходят с компьютера. Раньше здесь висела красная
    # ошибка «загрузка работать не будет» — она пугала зря.
    st.info("Это облачная копия. Токены площадок здесь не нужны: цифры "
            "приходят с компьютера, где идёт загрузка.")
else:
    try:
        keys = set(json.loads(secrets_path.read_text(encoding="utf-8")).keys())
    except (OSError, ValueError) as e:
        keys = set()
        st.error(f"secrets.json не читается: {e}")
    for name, field in [("Wildberries", "wb_token"),
                        ("Ozon, Client-Id", "ozon_client"),
                        ("Ozon, Api-Key", "ozon_key"),
                        ("МойСклад", "ms_token")]:
        ok = field in keys and bool(keys)
        st.markdown(f"{'✅' if field in keys else '⬜️'} {name} "
                    f"({'задан' if field in keys else 'не задан'})")

# ── команды ──
st.subheader("Команды обновления")
st.caption("Обновление идёт из терминала — так проще держать под рукой "
           "лимиты запросов. Кнопка «Обновить данные» слева только перечитывает "
           "базу, в площадки она не ходит.")

commands = {
    "Продажи WB (за период)": "py run.py wb 2025-12 2026-11",
    "Возвраты и размеры WB": "py run.py wb-returns",
    "Остатки WB (топ-30 артикулов)": "py run.py wb-stocks",
    "Продажи Ozon": "py run.py ozon 2025-12 2026-11",
    "Остатки МойСклада": "py run.py ms <имя склада>",
    "Штрафы WB": "py run.py penalties 30",
    "Неотправленные заказы": "py run.py orders",
    "Просроченные заказы": "py run.py overdue",
    "Excel-отчёт": "py run.py report",
    "Заказ ткани": "py run.py fabric --price=480 --mpi=2.2",
}
for label, cmd in commands.items():
    with st.container(border=True):
        st.markdown(f"**{label}**")
        st.code(cmd, language="bash")

# ── пороги ──
st.subheader("Пороги предупреждений")
st.caption("Задаются в config.py. Изменением порога меняются и предупреждения, "
           "и листы отчёта — правило живёт в одном месте.")
thresholds = {
    "Покрытие, недель": C.ALERT_COVER_WEEKS,
    "Падение продаж, %": C.ALERT_DROP_PCT,
    "Хуже рынка, п.п.": C.ALERT_DROP_EXTRA_PP,
    "Залежался, месяцев": C.ALERT_DEAD_MONTHS,
    "Штраф крупный, ₽": C.PENALTY_WARN_SUM,
    "Норматив сборки WB, ч": C.WB_SLA_HOURS,
    "Горим, часов": C.ORDER_WARN_HOURS,
}
st.dataframe(pd.DataFrame([{"Порог": k, "Значение": v}
                           for k, v in thresholds.items()]),
             hide_index=True, width="stretch", alt="Пороги предупреждений")
