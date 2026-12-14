"""Импорт Excel-выгрузок с проверкой колонок.

Правило проекта: если нужных колонок нет — программа сообщает об этом,
а не считает нули.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

import db

# схема импорта: колонка-назначение -> обязательность
SCHEMAS = {
    "wb_sales": {
        "required": ["Артикул", "Количество"],
        "optional": ["Дата", "Сумма", "Размер"],
    },
    "stocks": {
        "required": ["Артикул", "Остаток"],
        "optional": ["Склад", "Размер"],
    },
}


def check_columns(df: pd.DataFrame, kind: str) -> list[str]:
    """Список недостающих обязательных колонок."""
    sch = SCHEMAS.get(kind)
    if not sch:
        return [f"неизвестный тип импорта: {kind}"]
    cols = {str(c).strip().lower() for c in df.columns}
    missing = [c for c in sch["required"] if c.lower() not in cols]
    return missing


def import_file(path, kind: str, conn=None) -> dict:
    """Проверить и прочитать файл. Возвращает отчёт о проверке."""
    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": f"файл не найден: {p}"}
    try:
        df = pd.read_excel(p, dtype=str)
    except Exception as e:
        return {"ok": False, "error": f"не удалось прочитать: {e}"}

    missing = check_columns(df, kind)
    if missing:
        return {"ok": False,
                "error": f"в файле нет колонок: {', '.join(missing)}. "
                         f"Есть: {', '.join(str(c) for c in df.columns)}"}
    return {"ok": True, "rows": len(df),
            "columns": [str(c) for c in df.columns]}
