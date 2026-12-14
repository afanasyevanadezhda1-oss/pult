"""Обмен базой между своим компьютером и облаком.

Зачем: на бесплатном Streamlit Cloud диск стирается при каждом перезапуске,
а база с продажами и остатками — это файл. Держать её только в облаке
нельзя: данные пропадут.

Как устроено:
  * база живёт на своём компьютере, в data/pult.sqlite3;
  * после загрузки данных компьютер кладёт сжатый снимок в приватный
    репозиторий на GitHub (push);
  * облако при старте забирает снимок оттуда (pull) и работает с ним;
  * снимок сжатый: SQLite с текстом жмётся в несколько раз, иначе история
    коммитов раздувается.

Токен и адрес репозитория — в секретах, в коде их нет.
"""
from __future__ import annotations

import gzip
import io
from datetime import datetime, timedelta

import config as C

API = "https://api.github.com"
TIMEOUT = 30


def configured() -> bool:
    """Обмен настроен? Без токена и репозитория работаем локально."""
    return bool(C.GITHUB_TOKEN and C.GITHUB_REPO)


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {C.GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _url(path: str = "") -> str:
    return f"{API}/repos/{C.GITHUB_REPO}/contents/{path or C.DATA_FILE}.gz"


def _get_sha() -> str | None:
    """sha текущего файла — без него GitHub не даёт перезаписать."""
    import requests

    r = requests.get(_url(), headers=_headers(), timeout=TIMEOUT)
    if r.status_code == 200:
        return r.json().get("sha")
    return None


def _age_minutes() -> float | None:
    """Сколько минут локальной базе. None — файла нет."""
    if not C.DB_PATH.exists():
        return None
    delta = datetime.now() - datetime.fromtimestamp(C.DB_PATH.stat().st_mtime)
    return delta.total_seconds() / 60


def pull(force: bool = False) -> dict:
    """Забрать снимок из репозитория, если локальный старее допустимого.

    Успех:  {"ok": True, "updated": "...", "skipped": bool}
    Отказ:  {"ok": False, "reason": "..."}
    """
    if not configured():
        return {"ok": False, "reason": "обмен не настроен"}

    age = _age_minutes()
    if not force and age is not None and age < C.DATA_MAX_AGE_MIN:
        return {"ok": True, "skipped": True,
                "updated": datetime.fromtimestamp(
                    C.DB_PATH.stat().st_mtime).isoformat()}

    import requests

    try:
        r = requests.get(_url(), headers=_headers(), timeout=TIMEOUT)
    except requests.RequestException as e:
        return {"ok": False, "reason": f"нет связи с GitHub: {e}"}

    if r.status_code == 404:
        return {"ok": False, "reason": "в репозитории нет файла с базой"}
    if r.status_code in (401, 403):
        return {"ok": False,
                "reason": "GitHub не пускает: проверьте токен и доступ "
                          "к репозиторию"}
    if r.status_code != 200:
        return {"ok": False, "reason": f"GitHub ответил {r.status_code}"}

    # Ответ приходит JSON с base64, если не просили raw — просим raw ниже.
    try:
        js = r.json()
        import base64

        raw = base64.b64decode(js.get("content") or "")
    except (ValueError, TypeError):
        raw = r.content

    if not raw:
        return {"ok": False, "reason": "файл в репозитории пуст"}

    try:
        data = gzip.decompress(raw)
    except OSError as e:
        return {"ok": False, "reason": f"снимок повреждён: {e}"}

    C.DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = C.DB_PATH.with_suffix(".incoming")
    tmp.write_bytes(data)
    tmp.replace(C.DB_PATH)          # замена целиком, без полузаписанных баз
    return {"ok": True, "skipped": False,
            "updated": datetime.fromtimestamp(
                C.DB_PATH.stat().st_mtime).isoformat(),
            "size": len(data)}


def push(message: str = "") -> dict:
    """Положить сжатый снимок базы в репозиторий.

    Вызывается на своём компьютере после загрузки данных.
    """
    if not configured():
        return {"ok": False, "reason": "обмен не настроен"}
    if not C.DB_PATH.exists():
        return {"ok": False, "reason": "базы нет — нечего отправлять"}

    import base64

    import requests

    # SQLite пишет во временный журнал; перед чтением сводим его в основной
    # файл, иначе снимок может не содержать последних строк.
    try:
        import sqlite3

        with sqlite3.connect(str(C.DB_PATH)) as conn:
            conn.execute("PRAGMA wal_checkpoint(FULL)")
    except Exception:
        pass

    raw = C.DB_PATH.read_bytes()
    packed = gzip.compress(raw, compresslevel=6)

    body = {
        "message": message or f"данные {datetime.now():%Y-%m-%d %H:%M}",
        "content": base64.b64encode(packed).decode("ascii"),
    }
    sha = _get_sha()
    if sha:
        body["sha"] = sha

    try:
        r = requests.put(_url(), headers=_headers(), json=body,
                         timeout=TIMEOUT)
    except requests.RequestException as e:
        return {"ok": False, "reason": f"нет связи с GitHub: {e}"}

    if r.status_code not in (200, 201):
        return {"ok": False, "reason": f"GitHub ответил {r.status_code}: "
                                       f"{r.text[:200]}"}

    return {"ok": True, "size_raw": len(raw), "size_packed": len(packed),
            "ratio": round(len(packed) / len(raw), 2) if raw else 0}


def status() -> dict:
    """Что показать в боковой панели: когда данные и откуда."""
    age = _age_minutes()
    return {
        "configured": configured(),
        "age_min": None if age is None else round(age, 1),
        "fresh": age is not None and age < C.DATA_MAX_AGE_MIN,
        "updated": (datetime.fromtimestamp(C.DB_PATH.stat().st_mtime)
                    .isoformat() if age is not None else None),
    }
