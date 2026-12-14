"""Google-таблица через Apps Script.

Таблица закрытая, но внутрь неё встроен скрипт (Расширения → Apps Script),
который отдаёт данные по адресу вида

    https://script.google.com/macros/s/<длинный-id>/exec?token=<секрет>

Скрипт выполняется от имени владельца таблицы, поэтому ему доступно всё,
а постороннему — только то, что он знает секрет. Сама таблица по ссылке
не открывается никому.

Правило проекта: если данных нет — говорим причину, а не показываем ноль.
Поэтому функция возвращает либо строки, либо понятное объяснение.
"""
from __future__ import annotations

import json
from datetime import datetime

import requests

import config as C

CACHE = C.ROOT / "data" / "gsheet_cache.json"
CACHE_MINUTES = 10


def configured() -> bool:
    return bool(C.GSHEET_URL)


def _cache_read() -> dict | None:
    if not CACHE.exists():
        return None
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def _cache_write(payload: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(payload, ensure_ascii=False),
                     encoding="utf-8")


def fetch(force: bool = False) -> dict:
    """Прочитать все листы таблицы.

    Успех:  {"ok": True, "sheets": {"Лист": [[...], ...]}, "updated": "..."}
    Отказ:  {"ok": False, "reason": "...", "sheets": {...}|{}, "stale": bool}
    """
    if not configured():
        return {"ok": False, "sheets": {}, "updated": None, "stale": False,
                "reason": "Адрес скрипта не задан. Он появится в "
                          "secrets.json после того, как вы опубликуете "
                          "скрипт из таблицы."}

    cached = _cache_read()
    if cached and not force:
        try:
            age = (datetime.now()
                   - datetime.fromisoformat(cached["updated"])).total_seconds()
            if age < CACHE_MINUTES * 60:
                return {**cached, "stale": False, "from_cache": True}
        except (KeyError, ValueError):
            pass

    params = {"token": C.GSHEET_TOKEN} if C.GSHEET_TOKEN else {}
    try:
        r = requests.get(C.GSHEET_URL, params=params, timeout=45,
                         allow_redirects=True)
    except requests.RequestException as e:
        return _fail(f"Сеть недоступна: {e}", cached)

    if r.status_code != 200:
        return _fail(f"Скрипт ответил {r.status_code}. Проверьте, что "
                     f"развёртывание опубликовано для всех.", cached)

    try:
        data = r.json()
    except ValueError:
        head = r.text[:200].replace("\n", " ")
        return _fail(f"Ответ не JSON — вероятно, скрипт вернул страницу "
                     f"входа Google. Начало ответа: {head}", cached)

    if not data.get("ok"):
        return _fail(str(data.get("error") or "Скрипт отказал"), cached)

    payload = {"ok": True, "sheets": data.get("sheets") or {},
               "updated": datetime.now().isoformat(timespec="seconds"),
               "reason": ""}
    _cache_write(payload)
    return {**payload, "stale": False, "from_cache": False}


def _fail(reason: str, cached: dict | None) -> dict:
    if cached and cached.get("sheets"):
        return {"ok": False, "reason": reason, "sheets": cached["sheets"],
                "updated": cached.get("updated"), "stale": True,
                "from_cache": True}
    return {"ok": False, "reason": reason, "sheets": {},
            "updated": None, "stale": True, "from_cache": False}


# Заголовки на разных строках: у «Себес» они в первой, у остальных во
# второй (сверху строка с ценой). Ищем строку с «Артикул», а не угадываем.
HEADER_MARK = "артикул"


def as_table(rows: list) -> tuple[list, list]:
    """Разделить лист на заголовки и данные, ничего не переделывая.

    Строки и столбцы остаются как в таблице: заголовки нужны только для
    того, чтобы показать названия и искать по ним.
    """
    if not rows:
        return [], []
    at = 0
    for i, r in enumerate(rows[:5]):
        cells = " ".join(str(x).lower() for x in r)
        if HEADER_MARK in cells:
            at = i
            break
    head = [str(x).strip() for x in rows[at]]
    body = [r for r in rows[at + 1:] if any(str(x).strip() for x in r)]
    return head, body
