"""Штрафы и удержания Wildberries.

Источники (аналитика WB):
  1. measurement-penalties — занижение габаритов упаковки;
  2. deductions            — подмены и неверные вложения;
  3. goods-labeling        — отсутствие маркировки (не больше 31 дня за запрос).

Лимит категории contentanalytics — 1 запрос в минуту, и каждый 429 тоже
тратит квоту. Поэтому:
  * между запросами пауза PENALTY_PAUSE;
  * при просьбе подождать дольше MAX_WAIT — этап пропускается целиком
    (штрафы не должны блокировать выгрузку);
  * результат пишется в базу и повторно за тот же период не запрашивается.

ВАЖНО про привязку к FBS: deductions не отдаёт ни номера заказа, ни поставки —
только nmId, а схема (FBW/FBS) зашита в текст bonusType. Поэтому в строках
заказов такие удержания показывать нельзя, только в разрезе артикула.
"""
from __future__ import annotations

import hashlib
import time
from datetime import date, datetime, timedelta, timezone

import requests

import config as C
import db

SA_URL = "https://seller-analytics-api.wildberries.ru"
PENALTY_PAUSE = 65          # сек между запросами (лимит 1/мин)
MAX_WAIT = 75               # ждать дольше — не ждём, пропускаем этап
MAX_DAYS_LABELING = 31

_blocked_until = 0


def _headers():
    return {"Authorization": C.require_token("wb")}


def _get(name, url, params, attempts=3):
    """Запрос с учётом лимита. None — если данные получить нельзя сейчас."""
    global _blocked_until
    for attempt in range(1, attempts + 1):
        if _blocked_until and time.time() < _blocked_until:
            left = int(_blocked_until - time.time())
            print(f"    [{name}] категория заблокирована ещё {left} с — пропуск")
            return None
        try:
            r = requests.get(url, headers=_headers(), params=params, timeout=120)
        except requests.RequestException as e:
            print(f"    [{name}] сеть: {e}, повтор {attempt}/{attempts}")
            time.sleep(5 * attempt)
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            wait = 60
            for key in ("X-RateLimit-Retry", "Retry-After", "X-RateLimit-Reset"):
                raw = r.headers.get(key)
                if raw:
                    try:
                        wait = int(float(raw)) + 5
                    except ValueError:
                        pass
                    break
            if wait > MAX_WAIT:
                _blocked_until = time.time() + wait
                print(f"    [{name}] просят ждать {wait} с — этап пропущен")
                return None
            print(f"    [{name}] 429, ждём {wait} с")
            time.sleep(wait)
            continue
        print(f"    [{name}] ERR {r.status_code}: {r.text[:140]}")
        return None
    return None


def _paged(name, url, date_from: str, date_to: str):
    """Пагинация отчётов об удержаниях (общая схема у двух эндпоинтов)."""
    rows, offset = [], 0
    for _ in range(30):
        d = _get(name, url, {"dateFrom": date_from, "dateTo": date_to,
                             "limit": 1000, "offset": offset,
                             "sort": "dtBonus", "order": "desc"})
        if not d:
            break
        data = d.get("data") or {}
        got = data.get("reports") or []
        rows.extend(got)
        total = data.get("total") or 0
        print(f"    {name}: +{len(got)} (всего {len(rows)}/{total})")
        if len(rows) >= total or len(got) < 1000:
            break
        offset += len(got)
        time.sleep(PENALTY_PAUSE)
    return rows


def _relates(bonus_type) -> str:
    t = str(bonus_type or "").upper()
    if "FBW" in t:
        return "FBW"
    if "FBS" in t:
        return "FBS"
    return "не указано"


def _pid(*parts) -> str:
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def fetch(conn, days: int = 30, refresh: bool = False) -> int:
    """Загрузить штрафы за период. Возвращает число строк."""
    today = date.today().isoformat()
    key = f"pen_{today}_{days}"
    row = db.last_load(conn, "wb_penalties", key)
    if row and row["status"] == "ok" and not refresh:
        print(f"  Штрафы WB: уже загружены сегодня ({row['rows']} строк)")
        return row["rows"]

    d_from = (date.today() - timedelta(days=days)).isoformat()
    d_to = today
    print(f"  Штрафы WB за {d_from}…{d_to} (лимит 1 запрос/мин, ~3-5 минут)")

    arts = {str(r["nm_id"]): r["article"] for r in conn.execute(
        "SELECT nm_id, article FROM wb_sales WHERE article <> ''")}
    rows, blocked = [], False

    # 1. Занижение габаритов
    for p in _paged("габариты", f"{SA_URL}/api/analytics/v1/measurement-penalties",
                    d_from, d_to):
        amount, reversal = _num(p.get("penaltyAmount")), _num(p.get("reversalAmount"))
        nm = str(p.get("nmId") or "")
        rows.append((
            _pid("габариты", p.get("dtBonus"), nm, amount),
            "габариты", str(p.get("dtBonus") or "")[:10], nm, arts.get(nm, ""),
            "не указано", "", "", amount, reversal, round(amount - reversal, 2),
            str(p.get("subjectName") or ""),
            f"разница {p.get('prcOver')}%; замер {p.get('width')}x{p.get('length')}"
            f"x{p.get('height')} см, в карточке {p.get('widthSup')}x"
            f"{p.get('lengthSup')}x{p.get('heightSup')} см"
            + ("; обмер отменён" if p.get("isValid") is False else "")))
    time.sleep(PENALTY_PAUSE)

    # 2. Подмены и неверные вложения
    for p in _paged("подмены", f"{SA_URL}/api/analytics/v1/deductions",
                    d_from, d_to):
        amount = _num(p.get("bonusSumm"))
        nm = str(p.get("nmId") or "")
        rows.append((
            _pid("подмены", p.get("dtBonus"), nm, amount,
                 p.get("oldSku"), p.get("newSku")),
            str(p.get("bonusType") or "подмена/вложение"),
            str(p.get("dtBonus") or "")[:10], nm, arts.get(nm, ""),
            _relates(p.get("bonusType")), "", "", amount, 0, round(amount, 2), "",
            f"ожидали {p.get('oldVendorCode')} ({p.get('oldSku')}), "
            f"пришло {p.get('newVendorCode')} ({p.get('newSku')})"))
    time.sleep(PENALTY_PAUSE)

    # 3. Отсутствие маркировки — не больше 31 дня за запрос
    cur = date.today() - timedelta(days=days)
    end_all = date.today()
    while cur < end_all:
        end = min(cur + timedelta(days=MAX_DAYS_LABELING), end_all)
        d = _get("маркировка", f"{SA_URL}/api/v1/analytics/goods-labeling",
                 {"dateFrom": cur.isoformat(), "dateTo": end.isoformat()})
        if d is None:
            blocked = True
            break
        got = d.get("report") or []
        print(f"    маркировка {cur:%d.%m}-{end:%d.%m}: +{len(got)}")
        for p in got:
            amount = _num(p.get("amount"))
            nm = str(p.get("nmID") or "")
            income = str(p.get("incomeId") or "")
            rows.append((
                _pid("маркировка", p.get("date"), nm, amount, p.get("shkID")),
                "нет маркировки", str(p.get("date") or "")[:10], nm,
                arts.get(nm, ""), "FBS" if income else "", income, "",
                amount, 0, round(amount, 2), "",
                f"штрихкод {p.get('shkID')}, баркод {p.get('sku')}"))
        cur = end + timedelta(days=1)
        if cur < end_all:
            time.sleep(PENALTY_PAUSE)

    n = db.replace_penalties(conn, rows)
    total_due = sum(r[10] for r in rows)
    db.log(conn, "wb_penalties", key, n, "bad" if blocked else "ok",
           f"к удержанию {total_due:.0f} ₽" + ("; часть не получена" if blocked else ""))
    print(f"    штрафов: {n}, к удержанию {total_due:,.0f} ₽".replace(",", " "))
    return n
