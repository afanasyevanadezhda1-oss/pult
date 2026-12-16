"""Все заказы Wildberries и Ozon за период — раздел «Заказы».

Перенесено из выгрузки D:\\Project\\wb_ozon\\wb_ozon_orders.py. Отличия:
  - токены площадок берутся из secrets.json (config.require_token), а не
    вписаны в код;
  - результат пишется в таблицу orders_all одним снимком;
  - штрафы contentanalytics (габариты, подмены, маркировка) здесь НЕ
    запрашиваются повторно: их грузит sources/wb_penalties.py для раздела
    «Штрафы», а привязку «штраф → поставка» берём из таблицы penalties;
  - штрафы из финотчётов WB (фин-детализация) — главный источник: только
    там у штрафа есть srid заказа. Кэш по месяцам: data/wb_fin_cache.json.

Лимиты площадок бережем:
  - заказы WB: пачки по 30 дней, архив (старше 90 дней) — по месяцам;
  - статусы WB — пачками по 1000, стикеры — по 100;
  - finance WB: 2 запроса в сутки, поэтому закрытые месяцы кэшируются
    навсегда, текущий перекачивается не чаще FIN_REFRESH_HOURS часов;
  - Ozon: отправления — курсором по 100, штрихкоды — по 1000 offer_id,
    финансовые операции — по одному дню за запрос.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import requests

import config as C
import db

WB_URL = "https://marketplace-api.wildberries.ru"
SA_URL = "https://seller-analytics-api.wildberries.ru"   # аналитика (штрафы не берём)
FIN_URL = "https://finance-api.wildberries.ru"           # финские отчёты
OZON_URL = C.OZON_URL
MSK = timezone(timedelta(hours=3))
MAX_DAYS = 30

# Лимит категории `finance` по спеке: персональному токену — 1 запрос/мин,
# базовому — 2 запроса за 24 часа (интервал 12 ч). Каждый 429 тоже расходует
# квоту, а долбить её после блокировки — значит отодвигать следующую
# возможность получить штрафы ещё на сутки.
FIN_MAX_MONTHS = 3   # не больше этого числа календарных месяцев за прогон
FIN_BUDGET = 12      # потолок запросов к finance за прогон (месяц = 1-4 страницы)
# Текущий месяц добирает удержания задним числом, но перекачивать его каждый
# прогон нельзя: лимит категории `finance` — 2 запроса в сутки.
FIN_REFRESH_HOURS = 6
MAX_PENALTY_WAIT = 75  # дольше минуты ждать не смысла: выгрузка не должна вставать
PENALTY_PAUSE = 65     # пауза между страницами детализации

# Поля детализации, которые реально нужны: без списка WB отдаёт все ~84 поля
# на сотню тысяч строк, и выгрузка раздувается.
_FIN_FIELDS = ["rrdId", "srid", "giId", "nmId", "vendorCode", "penalty",
               "deduction", "bonusTypeName", "docTypeName", "rrDate", "saleDt",
               "retailAmount", "forPay"]

# Кэш по календарным месяцам: отчёты реализации задним числом не меняются,
# поэтому закрытый месяц качается один раз и навсегда.
_FIN_CACHE = str(C.DATA_DIR / "wb_fin_cache.json")

_OFFICES = {}          # {id: {"name", "city"}}
_WAREHOUSES = {}       # {id: {"name", "city", "office_id"}}
_SUPPLIES = {}         # {"<supplyId>": {name, city, office, point_id, ...}}
_SHIPPING_POINTS = {}  # {shippingPointId: {"name", "address", "city"}}
_OZON_WH = {}          # {warehouse_id: {"name", "city"}}
_FIN_BLOCKED = 0       # finance: сколько секунд ждать при 429 (0 = не блокировали)
_FIN_CALLS = 0         # сколько запросов к finance сделано за прогон


# ================================================================
# 1. КЛЮЧИ И HTTP
# ================================================================

def wb_headers():
    return {"Authorization": C.require_token("wb").strip()}


def ozon_headers():
    return {
        "Client-Id": str(C.require_token("ozon_client")).strip(),
        "Api-Key": str(C.require_token("ozon_key")).strip(),
        "Content-Type": "application/json",
    }


def http_json(method, url, *, headers, params=None, json_body=None, attempts=6):
    """Запрос к marketplace/Ozon API с ретраями на 429 и 5xx."""
    for attempt in range(1, attempts + 1):
        try:
            res = requests.request(method, url, headers=headers, params=params,
                                   json=json_body, timeout=90)
        except requests.exceptions.RequestException as e:
            print(f"    [сеть {e}] повтор {attempt}/{attempts}")
            time.sleep(5 * attempt)
            continue

        if res.status_code == 200:
            return res.json()
        if res.status_code == 429:
            wait = rate_wait(res, default=min(30 * attempt, 180))
            print(f"    [429] ждём {wait}с")
            time.sleep(wait)
            continue
        if res.status_code >= 500:
            time.sleep(5 * attempt)
            continue
        print(f"    [ERR {res.status_code}] {res.text[:200]}")
        return None
    return None


def rate_wait(res, default=70):
    """Сколько ждать по заголовкам лимитов. None — если сервер просит слишком долго."""
    for key in ("X-RateLimit-Retry", "Retry-After", "X-RateLimit-Reset"):
        raw = res.headers.get(key)
        if raw:
            try:
                return int(float(raw)) + 5
            except ValueError:
                pass
    return default


def patient_post(name, url, body, *, attempts=3):
    """POST к finance-api с бережным обращением с квотой.

    Каждый 429 расходует лимит категории `finance`, а при базовом токене она
    даёт 2 запроса в сутки. Поэтому: если нас уже заблокировали — не стучимся
    снова (это лишь отодвинуло бы окно на следующие сутки), а сразу отдаём
    None и дальше по этапу штрафы просто пропускаются.
    """
    global _FIN_BLOCKED, _FIN_CALLS
    if _FIN_BLOCKED:
        print(f"    [{name}] пропускаем: категория finance заблокирована "
              f"до конца окна (~{_FIN_BLOCKED // 3600} ч)")
        return None

    for attempt in range(1, attempts + 1):
        try:
            _FIN_CALLS += 1
            res = requests.post(url, headers=wb_headers(), json=body, timeout=300)
        except requests.exceptions.RequestException as e:
            print(f"    [{name}] сеть: {e}, повтор {attempt}/{attempts}")
            time.sleep(20)
            continue

        if res.status_code == 200:
            return res.json()
        if res.status_code == 204:
            return []
        if res.status_code == 429:
            wait = rate_wait(res)
            if wait > MAX_PENALTY_WAIT:
                _FIN_BLOCKED = max(_FIN_BLOCKED, wait)
                print(f"    [{name}] 429: WB просит ждать {wait}с (>1 часа). "
                      f"Пропускаем — лимит категории finance исчерпан, "
                      f"повторите позже.")
                return None
            print(f"    [{name}] 429, ждём {wait}с (попытка {attempt}/{attempts})")
            time.sleep(wait)
            continue
        print(f"    [{name}] ERR {res.status_code}: {res.text[:200]}")
        return None
    print(f"    [{name}] попыток исчерпано, пропускаем")
    return None


# ================================================================
# 2. ДАТЫ
# ================================================================

def parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def fmt_dt(value):
    dt = parse_dt(value)
    if dt is None:
        return str(value) if value else ""
    return dt.astimezone(MSK).strftime("%Y-%m-%d %H:%M:%S")


def first_of_day(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ================================================================
# 3. WB — СПРАВОЧНИКИ
# ================================================================

def wb_get_offices():
    """{officeId: {name, city}} — СЦ, склады и ПВЗ WB."""
    global _OFFICES
    if _OFFICES:
        return _OFFICES
    data = http_json("GET", f"{WB_URL}/api/v3/offices", headers=wb_headers())
    if isinstance(data, list):
        _OFFICES = {o.get("id"): {"name": o.get("name") or "",
                                  "city": o.get("city") or ""}
                    for o in data}
    return _OFFICES


def wb_get_warehouses():
    """{warehouseId: {name, city, office_id}} — склады продавца.

    Город берём из привязанного офиса: у склада продавца своего города нет.
    """
    global _WAREHOUSES
    if _WAREHOUSES:
        return _WAREHOUSES
    offices = wb_get_offices()
    data = http_json("GET", f"{WB_URL}/api/v3/warehouses", headers=wb_headers())
    if isinstance(data, list):
        for w in data:
            if w.get("isDeleting"):
                continue
            office = offices.get(w.get("officeId")) or {}
            _WAREHOUSES[w["id"]] = {"name": w.get("name") or "",
                                     "city": office.get("city", ""),
                                     "office_id": w.get("officeId")}
    return _WAREHOUSES


def wb_get_shipping_points():
    """{shippingPointId: {name, address}} — куда физически сдают поставку.

    Пункт отгрузки в поставке — это shippingPointId. Справочник берём из
    /api/v3/passes/offices — сортировочные центры, для которых продавцу нужен
    пропуск (именно там лежит «Москва (ВеИКИ), Липкинское ш., 2»).

    Метод /api/marketplace/v3/fbs/shipping-points WB отключил (404 «method is
    deprecated», release-notes 585), поэтому на id, которых нет в
    passes/offices, в wb_ship_point откатываемся на offices[] заказа: там
    всегда есть город пункта приёма.
    """
    global _SHIPPING_POINTS
    if _SHIPPING_POINTS:
        return _SHIPPING_POINTS

    def add(pid, name, address):
        if pid and pid not in _SHIPPING_POINTS:
            _SHIPPING_POINTS[pid] = {"name": name or "", "address": address or ""}

    data = http_json("GET", f"{WB_URL}/api/v3/passes/offices", headers=wb_headers())
    for o in data if isinstance(data, list) else []:
        add(o.get("id"), o.get("name"), o.get("address"))

    return _SHIPPING_POINTS


def wb_get_supplies():
    """{supplyId: данные поставки} — и с префиксом WB-GI-, и без него.

    Поставка — единственный носитель факта приёмки: shippingPointId это тот
    самый «Сегодня в сортировочный центр» из карточки поставки, а
    destinationOfficeId — склад WB, к которому привязан склад продавца.
    """
    global _SUPPLIES
    if _SUPPLIES:
        return _SUPPLIES
    offices = wb_get_offices()
    nxt = 0
    for _ in range(80):
        d = http_json("GET", f"{WB_URL}/api/v3/supplies", headers=wb_headers(),
                      params={"limit": 100, "next": nxt})
        if not d:
            break
        for s in d.get("supplies") or []:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            dest = offices.get(s.get("destinationOfficeId")) or {}
            info = {
                "id": sid,
                "name": s.get("name") or "",
                "city": dest.get("city", ""),
                "office": dest.get("name", ""),
                "point_id": s.get("shippingPointId"),
                "created_at": s.get("createdAt") or "",
                "closed_at": s.get("closedAt") or "",
                "shipping_dt": s.get("shippingDt") or "",
                "cargo_type": s.get("cargoType"),
                "done": s.get("done"),
            }
            _SUPPLIES[sid] = info
            _SUPPLIES.setdefault(sid.replace("WB-GI-", ""), info)
        nxt = d.get("next") or 0
        if not nxt:
            break
        time.sleep(0.25)
    return _SUPPLIES


# ================================================================
# 4. WB — СТАТУСЫ И ЗАКАЗЫ
# ================================================================

WB_STATUS = {
    "new": "новый", "confirm": "на сборке", "complete": "отгружен",
    "cancel": "отменён", "cancel_carrier": "отменён перевозчиком",
    "waiting": "ожидает сборки", "sorted": "отсортирован",
    "sold": "выкуп", "canceled": "отменён",
    "canceled_by_client": "отменён клиентом",
    "declined_by_client": "отклонён клиентом",
    "defect": "брак", "ready_for_pickup": "готов к выдаче",
    "accepted_by_carrier": "принят перевозчиком",
    "sent_to_carrier": "передан перевозчику",
}


def wb_status_text(supplier_st, wb_st):
    s = WB_STATUS.get(str(supplier_st or "").lower(), supplier_st or "")
    w = WB_STATUS.get(str(wb_st or "").lower(), wb_st or "")
    return " / ".join(p for p in (s, w) if p) or "неизвестен"


def wb_fetch_orders(date_from, date_to):
    """Текущие заказы (до 3 мес) + архив (старше 3 мес), чанками <=30 дней."""
    orders, seen = [], set()

    def add(page, archived):
        fresh = 0
        for o in page:
            oid = o.get("id")
            if not oid or oid in seen:
                continue
            created = parse_dt(o.get("createdAt"))
            # Архив отдаёт месяц целиком — оставляем только нужный период.
            if created and not (date_from <= created <= date_to):
                continue
            seen.add(oid)
            o["is_archive"] = archived
            orders.append(o)
            fresh += 1
        return fresh

    chunk = date_from
    while chunk < date_to:
        end = min(chunk + timedelta(days=MAX_DAYS), date_to)
        nxt = 0
        while True:
            d = http_json("GET", f"{WB_URL}/api/v3/orders", headers=wb_headers(),
                          params={"dateFrom": int(chunk.timestamp()),
                                  "dateTo": int(end.timestamp()),
                                  "limit": 1000, "next": nxt})
            if d is None:
                return orders
            page = d.get("orders") or []
            add(page, False)
            nxt = d.get("next") or 0
            print(f"    WB {chunk:%d.%m}-{end:%d.%m}: +{len(page)} (всего {len(orders)})")
            if not page or not nxt:
                break
            time.sleep(0.25)
        chunk = end

    cutoff = datetime.now(timezone.utc) - timedelta(days=90)
    if date_from < cutoff:
        cur = datetime(date_from.year, date_from.month, 1, tzinfo=timezone.utc)
        last = datetime(cutoff.year, cutoff.month, 1, tzinfo=timezone.utc)
        while cur <= last:
            nxt = 0
            while True:
                d = http_json("GET",
                              f"{WB_URL}/api/marketplace/v3/fbs/orders/archive",
                              headers=wb_headers(),
                              params={"year": cur.year, "month": cur.month,
                                      "limit": 1000, "next": nxt})
                if d is None:
                    return orders
                page = d.get("orders") or []
                add(page, True)
                nxt = d.get("next") or 0
                print(f"    WB архив {cur:%Y-%m}: +{len(page)} (всего {len(orders)})")
                if not page or not nxt:
                    break
                time.sleep(0.25)
            cur = (cur.replace(day=1) + timedelta(days=32)).replace(day=1)
    return orders


def wb_fetch_statuses(order_ids):
    """{order_id: {supplierStatus, wbStatus}} пачками по 1000."""
    statuses = {}
    for i in range(0, len(order_ids), 1000):
        d = http_json("POST", f"{WB_URL}/api/v3/orders/status", headers=wb_headers(),
                      json_body={"orders": order_ids[i:i + 1000]})
        if d:
            for o in d.get("orders") or []:
                statuses[o.get("id")] = {"supplierStatus": o.get("supplierStatus", ""),
                                         "wbStatus": o.get("wbStatus", "")}
        time.sleep(0.25)
    return statuses


def wb_fetch_stickers(order_ids):
    """{order_id: номер стикера} из /api/v3/orders/stickers.

    Стикер есть только у сборочных заданий в статусах confirm/complete.
    Номер стикера — это partA-partB (например 5897925-1566); поле barcode
    содержит зашифрованное буквенное значение, оно нам не подходит.
    type=zplv: нужен только номер, а svg/png вернули бы ~170 КБ base64
    на каждый стикер. orders по спецификации — числа (int64), не строки.
    """
    stickers = {}
    for i in range(0, len(order_ids), 100):
        try:
            chunk = [int(oid) for oid in order_ids[i:i + 100]]
        except (TypeError, ValueError):
            continue
        d = http_json("POST", f"{WB_URL}/api/v3/orders/stickers", headers=wb_headers(),
                      params={"type": "zplv", "width": 58, "height": 40},
                      json_body={"orders": chunk})
        if d:
            for s in d.get("stickers") or []:
                a, b = s.get("partA"), s.get("partB")
                if a and b:
                    stickers[s.get("orderId")] = f"{a}-{b}"
        time.sleep(0.25)
    return stickers


# ================================================================
# 5. WB — ШТРАФЫ ИЗ ФИН ОТЧЁТОВ (finance-api, кэш по месяцам)
# ================================================================

def _penalty(kind, date, nm, amount, reversal, subject, details,
             old_sku="", new_sku="", old_vendor="", relates="",
             supply="", srid=""):
    amount = float(amount or 0)
    reversal = float(reversal or 0)
    return {"Тип": kind, "Относится к": relates or "", "Дата": date,
            "Номер поставки": supply or "", "Srid заказа": srid or "",
            "Артикул WB": nm or "",
            "Баркод (ожидали)": old_sku or "", "Баркод (пришло)": new_sku or "",
            "Артикул продавца (ожидали)": old_vendor or "",
            "Сумма, ₽": round(amount, 2), "Сторно, ₽": round(reversal, 2),
            "К уплате, ₽": round(amount - reversal, 2),
            "Предмет": subject or "", "Подробности": details or ""}


def _fin_cache_load():
    try:
        with open(_FIN_CACHE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    # Значение либо список строк (старый формат), либо {"fetched", "rows"}.
    # Приводим к единому виду, чтобы не терять уже скачанные месяцы.
    cache = {}
    for ym, v in data.items():
        if isinstance(v, dict):
            cache[ym] = {"fetched": str(v.get("fetched") or ""),
                         "rows": v.get("rows") or []}
        elif isinstance(v, list):
            cache[ym] = {"fetched": "", "rows": v}
    return cache


def _fin_cache_save(cache):
    try:
        with open(_FIN_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    except OSError as e:
        print(f"    кэш финотчётов не сохранён: {e}")


def _fin_cache_fresh(entry, ym, current):
    """Нужно ли перекачивать месяц.

    Закрытый месяц не меняется никогда — он годен вечно. Текущий добирает
    удержания задним числом, но перекачивать его при каждом прогоне нельзя:
    лимит категории `finance` это 2 запроса в сутки, и весь бюджет уходил бы
    на октябрь, а сентябрь не доходил бы никогда. Поэтому текущий месяц
    считаем свежим, если его качали не раньше FIN_REFRESH_HOURS часов назад.
    """
    if ym != current:
        return True
    try:
        when = datetime.strptime(entry.get("fetched") or "",
                                 "%Y-%m-%dT%H:%M")
    except ValueError:
        return False
    age = datetime.now(MSK).replace(tzinfo=None) - when
    return age < timedelta(hours=FIN_REFRESH_HOURS)


def _fin_months(date_from, date_to):
    """['2026-05', ...] — календарные месяцы периода.

    Считаем по Москве: WB трактует переданные даты как московские, поэтому
    месяц должен делить период на той же границе, что и отчёт.
    """
    months = []
    cur = date_from.astimezone(MSK).replace(day=1)
    last = date_to.astimezone(MSK)
    while cur <= last:
        months.append(cur.strftime("%Y-%m"))
        cur = (cur.replace(day=1) + timedelta(days=32)).replace(day=1)
    return months


def _fin_rows_with_deductions(rows):
    """Только строки с удержаниями: их единицы на сотню тысяч, весь отчёт
    в кэш класть незачем."""
    out = []
    for r in rows:
        if _num(r.get("penalty")) or _num(r.get("deduction")):
            out.append(r)
    return out


def _fin_fetch_month(year, month):
    """Строки с удержаниями за календарный месяц, None — если квота.

    None и [] различаем принципиально: пустой месяц кэшируется и больше не
    запрашивается, а при 429 месяц остаётся некашанным и подтянется позже.
    """
    if _FIN_CALLS >= FIN_BUDGET:
        print(f"    фин-детализация {year}-{month:02d}: пропущена "
              f"(лимит {FIN_BUDGET} запросов к finance за прогон)")
        return None
    first = datetime(year, month, 1, tzinfo=timezone.utc)
    # WB понимает переданную дату как полночь по Москве, поэтому конец месяца
    # — это первое число следующего месяца: иначе последний день вылетал бы
    # из выборки. Соседние месяцы перекрываются на этой границе, а дубликаты
    # убираются по rrdId.
    last = (first + timedelta(days=32)).replace(day=1)
    kept, total, rrd = [], 0, 0
    for _ in range(30):
        page = patient_post("фин-детализация",
                            f"{FIN_URL}/api/finance/v1/sales-reports/detailed",
                            {"dateFrom": first.strftime("%Y-%m-%d"),
                             "dateTo": last.strftime("%Y-%m-%d"),
                             "limit": 100000, "rrdId": rrd,
                             "fields": _FIN_FIELDS})
        if page is None:
            return None
        if not page:
            break
        total += len(page)
        kept.extend(_fin_rows_with_deductions(page))
        if len(page) < 100000:
            break
        rrd = page[-1].get("rrdId") or 0
        if not rrd:
            break
        time.sleep(PENALTY_PAUSE)
    print(f"    фин-детализация {year}-{month:02d}: строк {total}, "
          f"с удержаниями {len(kept)}")
    return kept


def wb_fetch_fin_penalties(date_from, date_to):
    """Удержания из детализации отчётов реализации (finance-api).

    Единственный источник, где у штрафа FBS есть привязка к заказу: поле
    `srid`, которое по спецификации равно `rid` сборочного задания. Отчёты
    категории contentanalytics (габариты, подмены, маркировка) номера заказа
    не отдают вовсе, поэтому колонка «Штраф WB» без этого метода осталась бы
    пустой. Здесь же лежат и «прочие удержания» (`deduction`) с причиной в
    `bonusTypeName` — например «Штраф за нарушение срока передачи товара».

    Качаем по календарным месяцам и кэшируем: закрытые месяцы больше не
    меняются, поэтому за повторный прогон тратится квота только на текущий.
    """
    cache = _fin_cache_load()
    current = datetime.now(MSK).strftime("%Y-%m")
    raw, seen = [], set()

    months = _fin_months(date_from, date_to)
    if len(months) > FIN_MAX_MONTHS:
        print(f"    штрафы берём за {', '.join(months[-FIN_MAX_MONTHS:])} "
              f"(лимит {FIN_MAX_MONTHS} мес., ещё {len(months) - FIN_MAX_MONTHS} "
              f"не запрашиваем)")
        months = months[-FIN_MAX_MONTHS:]

    # Порядок важнее всего: лимит категории `finance` — 2 запроса в сутки,
    # поэтому сначала идут месяцы, которых в кэше нет вообще (у них данных
    # ноль), затем устаревшие, и только после них — свежие. Свежий месяц
    # пропустить нельзя: он ничего не стоит, но его строки нужны в выдаче —
    # иначе при полностью заполненном кэше колонка «Штраф WB» пустела.
    # Внутри групп — от свежего к старому.
    absent = [ym for ym in reversed(months) if ym not in cache]
    stale = [ym for ym in reversed(months)
             if ym in cache and not _fin_cache_fresh(cache[ym], ym, current)]
    fresh = [ym for ym in reversed(months)
             if ym in cache and _fin_cache_fresh(cache[ym], ym, current)]
    order = absent + stale + fresh

    for ym in order:
        entry = cache.get(ym)
        if entry and _fin_cache_fresh(entry, ym, current):
            rows = entry["rows"]
            print(f"    фин-детализация {ym}: {len(rows)} из кэша")
            raw.extend(rows)
            continue
        rows = _fin_fetch_month(int(ym[:4]), int(ym[5:]))
        if rows is None:
            # Квоты нет. Если месяц уже был в кэше, берём что есть: иначе
            # неудачная доутомка текущего месяца обнуляла бы его штрафы.
            if entry:
                print(f"    фин-детализация {ym}: квоты нет, беру {len(entry['rows'])} "
                      f"из кэша")
                raw.extend(entry["rows"])
            else:
                print(f"    фин-детализация {ym}: пропущена (квота)")
            continue
        cache[ym] = {"fetched": datetime.now(MSK).strftime("%Y-%m-%dT%H:%M"),
                     "rows": rows}
        raw.extend(rows)

    _fin_cache_save(cache)

    result = []
    for r in raw:
        key = r.get("rrdId")
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        penalty = _num(r.get("penalty"))
        deduction = _num(r.get("deduction"))
        reason = str(r.get("bonusTypeName") or "").strip()
        details = f"тип документа: {r.get('docTypeName') or ''}"
        if deduction:
            details += f"; удержание {deduction:,.2f} ₽"
        result.append(_penalty(
            reason or str(r.get("docTypeName") or "") or "удержание",
            fmt_dt(r.get("rrDate") or r.get("saleDt")), r.get("nmId"),
            penalty, 0, "", details,
            old_vendor=r.get("vendorCode"),
            relates="FBS" if r.get("srid") else "",
            supply=str(r.get("giId") or ""),
            srid=str(r.get("srid") or "")))

    print(f"  Удержаний из финотчётов WB: {len(result)}")
    return result


def _num(value):
    """WB отдаёт суммы строками ('1457.61'), иногда с запятой."""
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def _penalties_index(penalties, key_of):
    """{ключ: (сумма, причины)}: суммы складываются, причины склеиваются.

    На один заказ их может быть несколько строк удержаний (например штраф за
    срок передачи + доначисление логистики), поэтому причины собираем в
    упорядоченное множество, а не перезаписываем последней строкой.
    """
    acc = {}
    for p in penalties:
        key = key_of(p)
        if not key:
            continue
        amount, reasons = acc.setdefault(key, [0.0, []])
        reason = str(p.get("Тип") or "").strip()
        if reason and reason not in reasons:
            reasons.append(reason)
        acc[key][0] += p.get("К уплате, ₽", 0) or 0
    return {key: (round(amount, 2), "; ".join(reasons))
            for key, (amount, reasons) in acc.items()}


def penalties_by_srid(penalties):
    """{srid заказа: (сумма, причины)} — привязка из финских отчётов WB."""
    return _penalties_index(
        penalties, lambda p: str(p.get("Srid заказа") or "").strip())


def penalties_by_supply(penalties):
    """{номер поставки без WB-GI-: (сумма, причины)} — запасная привязка.

    К поставке привязан отчёт по маркировке (incomeId). Удержания за габариты
    и подмены/вложения номера поставки не имеют — они попадают сюда только
    если WB сам выдал incomeId.
    """
    return _penalties_index(
        penalties,
        lambda p: str(p.get("Номер поставки") or "").replace("WB-GI-", ""))


def _db_penalty_dicts(conn):
    """Штрафы из таблицы penalties (их грузит sources/wb_penalties.py) в том
    же словаре, что и финские.

    Так привязка «штраф → поставка» считается в одном месте и без повторных
    запросов к квоте contentanalytics: отчёт по маркировке отдаёт incomeId,
    то есть номер поставки.
    """
    out = []
    for r in conn.execute("SELECT kind, supply, amount, reversal FROM penalties "
                          "WHERE supply <> ''"):
        out.append({"Тип": r["kind"], "Номер поставки": r["supply"],
                    "К уплате, ₽": round((r["amount"] or 0)
                                         - (r["reversal"] or 0), 2)})
    return out


# ================================================================
# 6. WB — СБОРКА СТРОК
# ================================================================

_CITY_NOISE = {"СЦ", "ППТ", "Г", "Г.", "РФ", "Россия"}


def _norm_city(value):
    """Город из названия или адреса пункта: 'Москва (ВеИКИ)' -> 'Москва',
    'СЦ Казань: Вахитовский' -> 'Казань', 'Москва_Север' -> 'Москва'."""
    text = str(value or "").split("_")[0].split("(")[0].split(":")[0]
    words = [w for w in text.replace(",", " ").split() if w not in _CITY_NOISE]
    return " ".join(words).strip()


def _match_city(text, known):
    """Первый узнаваемый город внутри строки — надёжнее, чем разбор названия."""
    best = ""
    for city in known:
        if city and city in str(text or "") and len(city) > len(best):
            best = city
    return best


def wb_ship_point(supply, off_list, points, known_cities):
    """Куда сдали по факту: (пункт, город пункта).

    Пункт берём из поставки — shippingPointId это «Сегодня в сортировочный
    центр» из её карточки. WB отдаёт адрес не для всех id (часть справочников
    устаревает), поэтому без адреса откатываемся на offices[] заказа: там
    всегда есть город пункта приёма.
    """
    p = points.get(supply.get("point_id"))
    if p:
        text = ", ".join(x for x in (p.get("name"), p.get("address")) if x)
        if text:
            return text, (_match_city(text, known_cities)
                          or _norm_city(p.get("city")))
    if off_list:
        return str(off_list[0]), _norm_city(off_list[0])
    return "", ""


def wb_to_rows(orders, statuses, sticker_map, penalty_by_srid, penalty_by_supply):
    warehouses = wb_get_warehouses()
    offices = wb_get_offices()
    supplies = wb_get_supplies()
    points = wb_get_shipping_points()
    known_cities = {_norm_city(o.get("city")) for o in offices.values()}
    rows = []

    for o in orders:
        oid = o.get("id", "")
        prod = o.get("product") or {}

        st = statuses.get(oid)
        if st is None:
            raw = o.get("status")
            st = raw if isinstance(raw, dict) else {}

        # Склад продавца — откуда собираем.
        # warehouseId часто ссылается на удалённый склад, которого уже нет в
        # /api/v3/warehouses (32% заказов). Но в заказе всегда есть officeId —
        # ID склада WB, к которому привязан склад продавца (spec: officeId
        # nullable:false). Резолвим через него, даже если warehouseId неизвестен.
        wh = warehouses.get(o.get("warehouseId"))
        if wh:
            seller_wh, wh_city = wh["name"], wh["city"]
        elif o.get("warehouseId"):
            seller_wh = f"склад {o['warehouseId']} (нет в списке)"
            office = offices.get(o.get("officeId")) or {}
            wh_city = office.get("city", "") or _norm_city(office.get("name", ""))
        else:
            seller_wh, wh_city = "", ""

        supply_id = str(o.get("supplyId") or "")
        supply = supplies.get(supply_id) or supplies.get(
            supply_id.replace("WB-GI-", "")) or {}

        off_list = o.get("offices") or []
        ship_point, ship_city = wb_ship_point(supply, off_list, points, known_cities)
        if not ship_city:
            ship_city = _norm_city(supply.get("city"))

        if o.get("is_archive"):
            sticker = str(o.get("stickerId") or "")
        else:
            sticker = sticker_map.get(oid, "")

        # Разные города склада продавца и пункта приёма — то, что подсвечиваем
        diff = ""
        if wh_city and ship_city and _norm_city(wh_city) != _norm_city(ship_city):
            diff = "ДА"

        nm_id = o.get("nmId") or prod.get("nmId") or ""
        # Штраф ищем сначала по srid (детализация финотчётов: srid == rid
        # заказа), затем по номеру поставки (отчёт маркировки даёт только его).
        srid = str(o.get("rid") or "")
        wb_pen, wb_reason = penalty_by_srid.get(srid, ("", ""))
        if not wb_pen:
            wb_pen, wb_reason = penalty_by_supply.get(
                supply_id.replace("WB-GI-", ""), ("", ""))
        rows.append({
            "Ключ": str(oid),
            "Маркетплейс": "Wildberries",
            "Дата заказа": fmt_dt(o.get("createdAt", "")),
            "Номер заказа": o.get("rid") or o.get("orderUid") or "",
            "Номер сборочного задания": oid,
            "Номер поставки": supply_id,
            "Стикер": sticker,
            "Склад продавца": seller_wh,
            "Город склада": wh_city,
            "Пункт отгрузки": ship_point,
            "Разные города": diff,
            "Статус": wb_status_text(st.get("supplierStatus", ""), st.get("wbStatus", "")),
            "Артикул": str(o.get("article") or prod.get("article") or "").strip(),
            "Артикул WB": nm_id,
            # skus — баркоды товара. WB кладёт их на верхний уровень заказа,
            # а не в product; у одной карточки бывает несколько (на размер).
            "Штрихкод": "; ".join(str(s) for s in (o.get("skus") or [])),
            "Штраф WB, ₽": wb_pen if wb_pen else "",
            "Причина штрафа WB": wb_reason,
            "Штраф Ozon, ₽": "",
        })
    return rows


# ================================================================
# 7. OZON
# ================================================================

OZON_STATUS = {
    "awaiting_registration": "ожидает регистрации",
    "arbitration": "арбитраж",
    "awaiting_packaging": "ожидает упаковки",
    "awaiting_deliver": "ожидает отгрузки",
    "acceptance_in_progress": "приёмка идёт",
    "delivering": "в доставке",
    "driver_pick_up": "у курьера",
    "delivered": "доставлен",
    "cancelled": "отменён",
    "sent_by_seller": "отправлен продавцом",
    "canceled_by_client": "отменён клиентом",
}


def ozon_fetch(date_from, date_to):
    headers = ozon_headers()
    postings, seen = [], set()
    chunk = date_from
    while chunk < date_to:
        end = min(chunk + timedelta(days=MAX_DAYS), date_to)
        cursor = ""
        while True:
            d = http_json("POST", f"{OZON_URL}/v4/posting/fbs/list", headers=headers,
                          json_body={"dir": "asc", "limit": 100, "cursor": cursor,
                                     "filter": {"since": first_of_day(chunk),
                                                "to": first_of_day(end)}})
            if d is None:
                return postings
            page = d.get("postings") or []
            for p in page:
                key = p.get("posting_number")
                if key and key not in seen:
                    seen.add(key)
                    postings.append(p)
            cursor = d.get("cursor") or ""
            print(f"    Ozon {chunk:%d.%m}-{end:%d.%m}: +{len(page)} (всего {len(postings)})")
            if not page or not d.get("has_next") or not cursor:
                break
            time.sleep(0.3)
        chunk = end
    return postings


def _city_from_address(address):
    """Город из «Россия, Новосибирская Область, Новосибирск, Кр...».

    В /v2/warehouse/list отдельного поля города нет, только адрес, поэтому
    берём первую часть после «Россия», которая не является регионом.
    """
    parts = [p.strip() for p in str(address or "").split(",") if p.strip()]
    skip = ("область", "край", "республик", "автономн", "округ", "район")
    for part in parts:
        if part.lower() in ("россия", "russia"):
            continue
        if any(s in part.lower() for s in skip):
            continue
        if any(ch.isdigit() for ch in part):
            continue
        return part
    return ""


def ozon_get_warehouses():
    """{warehouse_id: {name, city}} — склады продавца из Ozon."""
    global _OZON_WH
    if _OZON_WH:
        return _OZON_WH
    cursor = ""
    for _ in range(20):
        d = http_json("POST", f"{OZON_URL}/v2/warehouse/list", headers=ozon_headers(),
                      json_body={"limit": 100, "cursor": cursor})
        if not d:
            break
        for w in d.get("warehouses") or []:
            addr = ((w.get("address_info") or {}).get("address")
                    or w.get("address") or "")
            _OZON_WH[w.get("warehouse_id")] = {
                "name": w.get("name") or "",
                "city": _city_from_address(addr),
            }
        cursor = d.get("cursor") or ""
        if not cursor or not d.get("has_next"):
            break
    return _OZON_WH


def ozon_city(warehouse_id, warehouse_name):
    """Город склада Ozon: по warehouse_id, иначе по названию."""
    whs = ozon_get_warehouses()
    city = (whs.get(warehouse_id) or {}).get("city", "")
    if city:
        return city
    for w in whs.values():
        if w["name"] and w["name"] == warehouse_name:
            return w["city"]
    return ""


OZON_PENALTY_TYPES = {
    93: "Превышение индекса ошибок (просрочка отгрузки)",
    94: "Отгрузка в нерекомендованный слот",
}


def _walk_fees(node, out):
    """Собирает любые пары {type_id, accrued} на любой глубине ответа Ozon.

    Финансовый ответ Ozon меняет форму от релиза к релизу (у отправления
    услуги в posting.products[].delivery.services, у товара в item_fees.fees[].fees[],
    у прочего в non_item_fee). Рекурсия переживает смену формы лучше, чем
    захардкоженный путь.
    """
    if isinstance(node, dict):
        if "type_id" in node and isinstance(node.get("accrued"), dict):
            out.append((node["type_id"], node["accrued"]))
            return
        for v in node.values():
            _walk_fees(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_fees(v, out)


def ozon_fetch_penalties(date_from, date_to):
    """Штрафы Ozon: просрочка отгрузки (type_id=93) и нерек. слот (94).

    Источник — финансовый API /v1/finance/accrual/by-day, заменивший
    отключённый 08.09.2026 /v3/finance/transaction/list. Метод отдаёт строго
    один день за запрос (body {"date": "ГГГГ-ММ-ДД"}), пагинация курсором last_id.
    unit_number записи = posting_number, поэтому штраф привязан к отправлению.

    Возвращает {posting_number: сумма} — она попадает в колонку «Штраф Ozon, ₽».
    """
    by_posting = {}
    days = (date_to.date() - date_from.date()).days + 1
    print(f"  Финансовые операции Ozon за {days} дн. (по суткам)...")

    for i in range(days):
        day = (date_from + timedelta(days=i)).strftime("%Y-%m-%d")
        last_id = ""
        for _ in range(50):  # предохранитель от бесконечной пагинации
            body = {"date": day}
            if last_id:
                body["last_id"] = last_id
            d = http_json("POST", f"{OZON_URL}/v1/finance/accrual/by-day",
                          headers=ozon_headers(), json_body=body)
            if not d:
                break
            accruals = d.get("accruals") or []
            if not accruals:
                break
            for a in accruals:
                fees = []
                _walk_fees(a, fees)
                for tid, acc in fees:
                    if tid not in OZON_PENALTY_TYPES:
                        continue
                    pn = str(a.get("unit_number") or "")
                    try:
                        amt = round(float(acc.get("amount") or 0), 2)
                    except (TypeError, ValueError):
                        continue
                    if pn:
                        by_posting[pn] = round(by_posting.get(pn, 0) + amt, 2)
            last_id = d.get("last_id") or ""
            if not last_id:
                break
        time.sleep(0.2)

    total = sum(abs(v) for v in by_posting.values())
    print(f"  Штрафов Ozon: {len(by_posting)} отправлений на {total:,.2f} ₽")
    return by_posting


def ozon_barcodes(postings):
    """{offer_id: штрихкоды} — массовый запрос /v3/product/info/list.

    Отправление не отдаёт barcodes, но товарный метод — все 100%.
    """
    offer_ids = sorted({
        pr.get("offer_id")
        for p in postings
        for pr in (p.get("products") or [])
        if pr.get("offer_id")
    })
    barcode_map = {}
    if offer_ids:
        print(f"  Штрихкоды Ozon ({len(offer_ids)} товаров)...")
        for i in range(0, len(offer_ids), 1000):
            chunk = offer_ids[i:i + 1000]
            d = http_json("POST", f"{OZON_URL}/v3/product/info/list",
                          headers=ozon_headers(),
                          json_body={"offer_id": chunk, "product_id": [], "sku": []})
            for it in (d or {}).get("items") or []:
                barcode_map[it.get("offer_id")] = "; ".join(
                    str(b) for b in (it.get("barcodes") or []))
            time.sleep(0.3)
        print(f"  штрихкодов получено: "
              f"{sum(1 for v in barcode_map.values() if v)}")
    return barcode_map


def ozon_to_rows(postings, penalty_by_posting, barcode_map=None):
    if barcode_map is None:
        barcode_map = {}
    rows = []
    for p in postings:
        dm = p.get("delivery_method") or {}
        status = OZON_STATUS.get(str(p.get("status") or "").lower(), p.get("status") or "")
        substatus = p.get("substatus") or ""
        if substatus and substatus != p.get("status"):
            status = f"{status} / {substatus}" if status else substatus

        # Склад продавца у Ozon — склад назначения: отгружаем сами,
        # фактической точки сдачи в Seller API нет, barcodes в списке null.
        dest = dm.get("warehouse") or dm.get("destination_place_name") or ""
        city = ozon_city(dm.get("warehouse_id"), dest)
        posting = p.get("posting_number", "")
        products = p.get("products") or [{}]
        for n, prod in enumerate(products):
            # Ключ строки: у одиночного отправления — номер posting_number,
            # у многопозиционного добавляем артикул, чтобы строки не слипались.
            key = posting if len(products) == 1 else f"{posting}|{prod.get('offer_id') or n}"
            rows.append({
                "Ключ": key,
                "Маркетплейс": "Ozon",
                "Дата заказа": fmt_dt(p.get("in_process_at", "")),
                "Номер заказа": p.get("order_number") or p.get("order_id") or "",
                "Номер сборочного задания": posting,
                "Номер поставки": p.get("tracking_number") or "",
                "Стикер": "",
                "Склад продавца": dest,
                "Город склада": city,
                "Пункт отгрузки": "",
                "Разные города": "",
                "Статус": status,
                "Артикул": prod.get("offer_id", ""),
                "Артикул WB": prod.get("sku", ""),
                "Штрихкод": barcode_map.get(prod.get("offer_id", ""), ""),
                "Штраф WB, ₽": "",
                "Причина штрафа WB": "",
                # Штраф Ozon привязан к отправлению (unit_number = posting_number)
                "Штраф Ozon, ₽": penalty_by_posting.get(posting, ""),
            })
    return rows


# ================================================================
# 8. ЗАГРУЗКА В БАЗУ
# ================================================================

def _row_to_tuple(r: dict) -> tuple:
    """Словарь строки выгрузки → кортеж для таблицы orders_all."""
    wb_pen = r["Штраф WB, ₽"]
    oz_pen = r["Штраф Ozon, ₽"]
    return (
        r["Маркетплейс"],
        str(r["Ключ"]),
        str(r["Номер заказа"]),
        str(r["Артикул"]),
        str(r["Артикул WB"]),
        str(r["Штрихкод"]),
        str(r["Статус"]),
        str(r["Склад продавца"]),
        str(r["Город склада"]),
        str(r["Пункт отгрузки"]),
        str(r["Разные города"]),
        str(r["Стикер"]),
        str(r["Номер поставки"]),
        str(r["Номер сборочного задания"]),
        r["Дата заказа"].replace(" ", "T"),
        1,
        float(wb_pen) if isinstance(wb_pen, (int, float)) else 0.0,
        str(r["Причина штрафа WB"] or ""),
        float(oz_pen) if isinstance(oz_pen, (int, float)) else 0.0,
    )


def fetch(conn, days: int = 90, refresh: bool = False) -> int:
    """Загрузить все заказы за период одним снимком. Возвращает число строк.

    Один снимок за день на каждый период: повторный запуск в тот же день с
    тем же числом дней ничего не качает (ключ загрузки — дата:дни), если не
    передан refresh=True.
    """
    global _FIN_BLOCKED, _FIN_CALLS
    _FIN_BLOCKED = _FIN_CALLS = 0

    snapshot = datetime.now().isoformat(timespec="seconds")
    key = f"{snapshot[:10]}:{days}"
    row = db.last_load(conn, "orders_all", key)
    if row and row["status"] == "ok" and not refresh:
        print(f"  Все заказы: уже загружены сегодня ({row['rows']} строк)")
        return row["rows"]

    now = datetime.now(timezone.utc)
    date_from = now - timedelta(days=days)
    print(f"\n  Все заказы WB + Ozon за {days} дн. "
          f"({date_from.astimezone(MSK):%Y-%m-%d} — {now.astimezone(MSK):%Y-%m-%d})")

    # --- Wildberries ---
    print("  Справочники WB: офисы, склады, поставки...")
    wb_get_offices()
    wb_get_warehouses()
    wb_get_supplies()
    print(f"  офисов WB: {len(_OFFICES)}, складов продавца: {len(_WAREHOUSES)}, "
          f"поставок: {len(_SUPPLIES)}")

    orders = wb_fetch_orders(date_from, now)
    print(f"  Заказов WB: {len(orders)}")
    statuses = wb_fetch_statuses([o["id"] for o in orders]) if orders else {}
    current_ids = [o["id"] for o in orders if not o.get("is_archive")]
    print(f"  Стикеры ({len(current_ids)} текущих заказов)...")
    sticker_map = wb_fetch_stickers(current_ids) if current_ids else {}

    # Штрафы: финотчёты (srid заказа) + штрафы из таблицы penalties
    # (привязка к поставке, их грузит sources/wb_penalties.py).
    print(f"  Штрафы WB из финотчётов (не больше {FIN_MAX_MONTHS} мес.)...")
    fin_penalties = wb_fetch_fin_penalties(date_from, now)
    all_penalties = fin_penalties + _db_penalty_dicts(conn)
    by_srid = penalties_by_srid(all_penalties)
    by_supply = penalties_by_supply(all_penalties)

    wb_rows = wb_to_rows(orders, statuses, sticker_map, by_srid, by_supply)
    hit = sum(1 for r in wb_rows if r["Штраф WB, ₽"] != "")
    total = sum(r["Штраф WB, ₽"] for r in wb_rows
                if isinstance(r["Штраф WB, ₽"], (int, float)))
    print(f"  Штрафов WB привязано к заказам: {hit} на {total:,.2f} ₽")
    if fin_penalties and not hit:
        print("  ничего не привязано — примеры srid из финотчётов:")
        for p in fin_penalties[:5]:
            print(f"    srid={p.get('Srid заказа') or '—'} "
                  f"поставка={p.get('Номер поставки') or '—'} "
                  f"{p.get('Тип')} {p.get('К уплате, ₽')} ₽")

    # --- Ozon ---
    print("\n  Ozon: отправления...")
    postings = ozon_fetch(date_from, now)
    print(f"  Отправлений Ozon: {len(postings)}")
    oz_pen = ozon_fetch_penalties(date_from, now) if postings else {}
    oz_rows = ozon_to_rows(postings, oz_pen, ozon_barcodes(postings))

    rows = [_row_to_tuple(r) for r in wb_rows + oz_rows]
    n = db.replace_orders_all(conn, snapshot, rows)
    note = f"WB {len(wb_rows)}, Ozon {len(oz_rows)}"
    if _FIN_BLOCKED:
        note += "; штрафы WB получены не полностью (квота finance)"
    db.log(conn, "orders_all", key, n, "ok" if rows else "bad", note)
    print(f"  Всего строк: {n} ({note})")
    return n