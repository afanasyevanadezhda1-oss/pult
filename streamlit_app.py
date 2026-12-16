"""Пульт — приложение в браузере.

Запуск:
    cd D:\\Пульт
    py -m streamlit run streamlit_app.py

Все расчёты — в calc.py и alerts.py. Здесь только показ.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

import auth
import config as C
import data_sync
import ui

st.set_page_config(page_title="Пульт", page_icon=":material/monitoring:",
                   layout="wide")

# Вход проверяется до меню: пока пароля нет, ни одна страница не отрисуется.
auth.require()

# ── в облаке базы нет: забираем снимок с GitHub ──
# Признак облака — отсутствие secrets.json: на своём компьютере он есть
# всегда, в облаке секреты приходят через st.secrets.
IN_CLOUD = not C.SECRETS.exists()

if IN_CLOUD and not C.DB_PATH.exists():
    # sqlite3.connect() при отсутствии файла создаёт пустую базу, и каждая
    # страница показала бы нули. Это хуже, чем признание: ноль здесь значит
    # «ничего не загружено», а не «продаж не было». Поэтому останавливаемся.
    if data_sync.configured():
        got = data_sync.pull()
        if got["ok"]:
            st.rerun()
        reason = got["reason"]
    else:
        # getattr на случай, что в облаке застрял старый data_sync без этой
        # функции: падать красным экраном хуже, чем общее «не настроен».
        lack = getattr(data_sync, 'missing', lambda: [])()
        reason = ("в настройках облака нет: " + ", ".join(lack)
                  if lack else "обмен с компьютером не настроен")

    st.error("Данные не получены: " + reason)

    if "не пускает" in reason:
        # Ключ есть, но GitHub его не принял. Значит в облаке вставлен не
        # тот — сравните отпечаток выше с secrets.json на компьютере.
        st.caption("Ключ в настройках облака не совпадает с рабочим. "
                   "Сравните отпечаток выше с `github_token` в "
                   "`D:\\Пульт\\secrets.json`: начало и конец должны "
                   "совпадать.")
    else:
        st.caption("Приложение работает, но цифр нет — и я их не выдумываю. "
                   "Проверьте, что компьютер с базой включён и отправляет "
                   "данные командой `py run.py push`.")
    st.stop()

# Разделы меню. Основные — всегда на виду, дополнительные — в свёрнутом
# блоке «Дополнительно»: они нужны реже.
MAIN_PAGES = [
    st.Page("app_pages/home.py", title="Сводка",
            icon=":material/dashboard:", default=True),
    st.Page("app_pages/sales.py", title="Продажи",
            icon=":material/trending_up:"),
    st.Page("app_pages/stocks.py", title="Остатки",
            icon=":material/inventory_2:"),
    st.Page("app_pages/orders.py", title="Неотправленные заказы",
            icon=":material/schedule:"),
    st.Page("app_pages/all_orders.py", title="Заказы",
            icon=":material/local_shipping:"),
    st.Page("app_pages/penalties.py", title="Штрафы",
            icon=":material/gavel:"),
    st.Page("app_pages/barcodes.py", title="Баркоды",
            icon=":material/barcode_reader:"),
    st.Page("app_pages/settings.py", title="Настройки",
            icon=":material/settings:"),
]
EXTRA_PAGES = [
    st.Page("app_pages/fabric.py", title="Заказ ткани",
            icon=":material/content_cut:"),
    st.Page("app_pages/forecast.py", title="Прогноз",
            icon=":material/insights:"),
]

# position="hidden": встроенное меню не рисуем, ссылки ставим сами в боковой
# панели. Только так часть пунктов можно убрать в сворачиваемый блок:
# штатный заголовок секции st.navigation в боковой панели не сворачивается.
page = st.navigation(MAIN_PAGES + EXTRA_PAGES, position="hidden")

with st.sidebar:
    for _p in MAIN_PAGES:
        st.page_link(_p, label=_p.title, icon=_p.icon)
    # На странице из дополнительных блок раскрыт — видно, где находишься.
    with st.expander("Дополнительно", expanded=page in EXTRA_PAGES):
        for _p in EXTRA_PAGES:
            st.page_link(_p, label=_p.title, icon=_p.icon)

    # Время берём из базы, а не из часов: если данные не грузились сутки,
    # так и напишем — иначе «Данные на сегодня» вводит в заблуждение.
    _when = ui.load_data_time()
    if _when:
        st.caption(f"Данные от {ui.ago(_when)}")
    else:
        st.caption("Данные ещё не загружались")

    if IN_CLOUD:
        _sync = data_sync.status()
        if _sync.get("updated"):
            st.caption(f"Копия с компьютера: {ui.ago(_sync['updated'])}")
        if not _sync.get("fresh"):
            st.warning("Копия давняя — цифры могли устареть. "
                       "Включите компьютер и отправьте данные.", icon=":material/schedule:")
        st.caption("Цифры приходят с компьютера. Обновление — там же, "
                   "чтобы не тратить лимиты площадок.")
    else:
        if st.button("Обновить данные", icon=":material/refresh:",
                     width="stretch"):
            ui.refresh_all()
            st.rerun()
        st.caption("Обновить из площадок — командами в терминале, "
                   "чтобы беречь лимиты API.")

    auth.logout_button()

page.run()
