"""Настройки проекта «Пульт».

Секреты (токены) лежат в secrets.json рядом с этим файлом и НЕ попадают
в код. Файл secrets.json в репозиторий не добавляется.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
OUT_DIR = ROOT / "out"
DB_PATH = DATA_DIR / "pult.sqlite3"
SECRETS = ROOT / "secrets.json"

for _d in (DATA_DIR, CACHE_DIR, OUT_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def _cloud_secrets() -> dict:
    """Секреты облака. На Streamlit Cloud они лежат в st.secrets, а не в
    secrets.json — файла там нет и быть не должно.

    Импорт streamlit здесь нарочно поздний и в try: config.py вызывают и
    из командной строки, где streamlit не нужен и может быть не установлен.
    """
    try:
        import streamlit as st

        return dict(st.secrets)
    except Exception as e:
        # Раньше здесь молча возвращался пустой словарь, и приложение
        # выглядело так, будто ключей не вписали. Часто причина другая:
        # опечатка в TOML — тогда st.secrets падает целиком.
        print(f'[config] облачные секреты не прочитаны: {type(e).__name__}: {e}')
        return {}


def _load_secrets() -> dict:
    """Сначала secrets.json (свой компьютер), потом облако.

    Порядок именно такой: локально файл главнее, чтобы случайно не
    подхватить чужие ключи из окружения.
    """
    if SECRETS.exists():
        try:
            return json.loads(SECRETS.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"[config] не удалось прочитать secrets.json: {e}")
    return _cloud_secrets()


_secrets = _load_secrets()

WB_TOKEN = _secrets.get("wb_token") or os.getenv("WB_TOKEN", "")
OZON_CLIENT = _secrets.get("ozon_client") or os.getenv("OZON_CLIENT", "")
OZON_KEY = _secrets.get("ozon_key") or os.getenv("OZON_KEY", "")
MS_TOKEN = _secrets.get("ms_token") or os.getenv("MS_TOKEN", "")

# ── Заказы и штрафы ──
WB_SLA_HOURS = 24            # норматив сборки WB: от заказа до отгрузки, часов
ORDER_WARN_HOURS = 3         # «горит» жёлтым, если до срока меньше этого
ORDER_Soon_HOURS = 24        # светло-жёлтым, если срок сегодня
PENALTY_WARN_SUM = 1000      # штраф больше этой суммы — предупреждение

WB_ANALYTICS = "https://seller-analytics-api.wildberries.ru/api/v2/nm-report"
WB_STAT = "https://statistics-api.wildberries.ru/api/v1/supplier"
WB_STOCKS = "https://seller-analytics-api.wildberries.ru/api/v2/stocks-report"
OZON_URL = "https://api-seller.ozon.ru"
MS_URL = "https://api.moysklad.ru/api/remap/1.2"

# ── Google-таблица ──
# Читаем через Apps Script внутри таблицы: таблица остаётся закрытой,
# наружу отдаётся только JSON по секретному адресу.
GSHEET_ID = "1WoxipqwrQfvVswoFFY5NoadkhwZKW1trvkawFTr_eMU"
GSHEET_GID = "208461923"
GSHEET_EDIT = (f"https://docs.google.com/spreadsheets/d/{GSHEET_ID}"
               f"/edit?gid={GSHEET_GID}")
# Заполняется в secrets.json: gsheet_url и gsheet_token.
GSHEET_URL = _secrets.get("gsheet_url") or os.getenv("GSHEET_URL", "")
GSHEET_TOKEN = (_secrets.get("gsheet_token")
                or os.getenv("GSHEET_TOKEN", ""))

# ── Вход в приложение ──
# Пусто — входа нет (так на своём компьютере). Задан — приложение
# спрашивает пароль один раз за сессию.
APP_PASSWORD = (_secrets.get("app_password")
                or os.getenv("APP_PASSWORD", ""))

# ── Обмен данными с облаком ──
# База лежит на своём компьютере, облако её забирает из приватного
# репозитория. Пусто — значит обмен не настроен, работаем локально.
GITHUB_TOKEN = (_secrets.get("github_token")
                or os.getenv("GITHUB_TOKEN", ""))
GITHUB_REPO = (_secrets.get("github_repo")
               or os.getenv("GITHUB_REPO", ""))       # владелец/репозиторий
DATA_FILE = "pult.sqlite3"
# Через сколько минут считать локальную копию устаревшей и сходить в облако.
DATA_MAX_AGE_MIN = 15

# ── Правила проекта (зафиксированы в docs/brief.md) ──
RETURN_WINDOW_DAYS = 90      # глубина фактических возвратов
SIZE_WINDOW_DAYS = 90        # глубина детализации по размерам (предел WB)
FORECAST_MONTHS = 6          # горизонт прогноза
STOCK_WEEKS = 4              # страховой запас, недель
LEAD_WEEKS = 8               # срок поставки ткани, недель
WASTE_PCT = 10               # потери при раскрое, %

# ── Заказ ткани (значения можно переопределить командой `run.py fabric`) ──
FABRIC_NAME = "Ткань основная"     # как называем ткань в отчёте
FABRIC_PRICE = 0.0                 # цена за погонный метр, ₽; 0 = не задана
FABRIC_METERS_PER_ITEM = 2.5       # метраж на одно изделие, м

# ── Пороги предупреждений ──
ALERT_COVER_WEEKS = 4        # остатка меньше N недель — предупреждение
ALERT_DROP_PCT = 50          # падение продаж месяц к месяцу, %
ALERT_DROP_EXTRA_PP = 20     # насколько хуже общего спада, п.п.
ALERT_DEAD_MONTHS = 3        # нет продаж N месяцев при остатке — залежалось
ALERT_BAD_DATA_RATIO = 5     # строк больше ожидаемого в N раз — битые данные


def require_token(name: str) -> str:
    """Вернуть токен или объяснить, чего не хватает."""
    val = {"wb": WB_TOKEN, "ozon_client": OZON_CLIENT,
           "ozon_key": OZON_KEY, "ms": MS_TOKEN}.get(name, "")
    if not val:
        raise SystemExit(
            f"Нет доступа «{name}». Создайте {SECRETS} с полями: "
            "wb_token, ozon_client, ozon_key, ms_token.")
    return val
