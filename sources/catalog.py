"""Справочник товаров из Google-таблицы: баркод → артикул, размер, себес.

Таблица — единственный источник, где баркод и размер стоят рядом. Без него
площадки отдают остатки то по баркоду, то по артикулу, и одно и то же
изделие выглядит тремя разными товарами.

Читаем только те листы, которые названы в config.GSHEET_SHEETS.
"""
from __future__ import annotations

import re
from pathlib import Path

import config as C
from sources import gsheets

CACHE = C.ROOT / "data" / "catalog.json"

# ШК выглядит как 8-14 цифр. В листах попадаются номера строк и артикулы —
# их в справочник не берём.
BARCODE_RE = re.compile(r"^\d{8,14}$")

# Порядок важен: раньше идут свежие листы, поздние их не перекрывают.
SHEETS = ("Себес", "Баркоды 09.07.25", "Баркоды", "Киргизия")

WANTED = ("article", "supplier", "ozon", "barcode", "size", "name", "color")

LABELS = {
    "article": ("артикул вб", "артикул wb"),
    "supplier": ("поставщик",),
    "ozon": ("артикул озон",),
    "barcode": ("баркод",),
    "size": ("размер",),
    "name": ("наименование",),
    "color": ("цвет",),
}


def _norm(v) -> str:
    """Значение ячейки к сопоставимому виду."""
    return str(v or "").strip().strip("'\"").replace("\u00a0", " ")


def _columns(head: list) -> dict:
    """Индекс первой подходящей колонки для каждого нужного поля."""
    out = {}
    for i, h in enumerate(head):
        t = str(h).lower().strip()
        for key, marks in LABELS.items():
            if key not in out and any(m in t for m in marks):
                out[key] = i
    return out


def build() -> dict:
    """Баркод → {article, size, name, color, ozon, cost}.

    При расхождении между листами побеждает первый: листы перечислены от
    свежих к старым. Расхождения считаются, но не молча.
    """
    data = gsheets.fetch()
    if not data["ok"]:
        return {"ok": False, "reason": data["reason"], "items": {},
                "conflicts": 0, "updated": data.get("updated")}

    items: dict[str, dict] = {}
    conflicts = 0
    seen_sheets = []

    for name in SHEETS:
        rows = data["sheets"].get(name)
        if rows is None:
            continue
        seen_sheets.append(name)
        head, body = gsheets.as_table(rows)
        cols = _columns(head)
        if "barcode" not in cols or "size" not in cols:
            continue

        for r in body:
            def g(key):
                i = cols.get(key)
                return _norm(r[i]) if i is not None and i < len(r) else ""

            bc = g("barcode")
            if not BARCODE_RE.match(bc):
                continue
            article = g("supplier") or g("article")
            if not article:
                continue

            rec = {"article": article, "size": g("size"), "name": g("name"),
                   "color": g("color"), "ozon": g("ozon"), "sheet": name}
            if bc in items:
                # Пустая ячейка — не расхождение: в «Себес» размер заполнен
                # не везде. Дополняем тем, что знаем, и только если оба
                # значения непустые и разные — это настоящий конфликт.
                old = items[bc]
                if not old["size"] and rec["size"]:
                    old["size"] = rec["size"]
                elif old["size"] and rec["size"]                         and old["size"] != rec["size"]:
                    conflicts += 1
                if not old["color"] and rec["color"]:
                    old["color"] = rec["color"]
                if not old["name"] and rec["name"]:
                    old["name"] = rec["name"]
                continue
            items[bc] = rec

    return {"ok": True, "reason": "", "items": items, "conflicts": conflicts,
            "updated": data.get("updated"), "sheets": seen_sheets}


def load(force: bool = False) -> dict:
    """Справочник с кэшем: свежие данные из таблицы, иначе прошлые."""
    fresh = force or not CACHE.exists()
    if not fresh:
        try:
            import json
            from datetime import datetime, timedelta

            age = datetime.now() - datetime.fromtimestamp(
                CACHE.stat().st_mtime)
            fresh = age > timedelta(minutes=gsheets.CACHE_MINUTES)
        except OSError:
            fresh = True

    if fresh:
        built = build()
        if built["ok"]:
            import json
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps(
                {"updated": built["updated"], "conflicts": built["conflicts"],
                 "items": built["items"]}, ensure_ascii=False),
                encoding="utf-8")
            return built
        if CACHE.exists():
            import json
            try:
                old = json.loads(CACHE.read_text(encoding="utf-8"))
                old.update(ok=False, reason=built["reason"], stale=True)
                return old
            except ValueError:
                pass
        return built

    import json
    try:
        old = json.loads(CACHE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return load(force=True)
    old.setdefault("ok", True)
    old.setdefault("reason", "")
    old.setdefault("stale", False)
    return old


def by_article(catalog: dict) -> dict:
    """Артикул → {размер: баркод}. Для сопоставления с остатками."""
    out = {}
    for rec in catalog.get("items", {}).values():
        out.setdefault(rec["article"], {})
        if rec["size"]:
            out[rec["article"]][rec["size"]] = None
    return out
