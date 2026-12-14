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
import json
from datetime import datetime, timedelta

import config as C

API = "https://api.github.com"
TIMEOUT = 30


def _fingerprint() -> str:
    """Первые и последние знаки ключа — по ним сверяют компьютер и облако.

    Весь ключ не показываем: страница видна сотрудникам.
    """
    tok = C.GITHUB_TOKEN
    if not tok:
        return "нет"
    if len(tok) < 12:
        return f"слишком короткий ({len(tok)})"
    return f"{tok[:7]}…{tok[-4:]}, {len(tok)} знаков"


def missing() -> list[str]:
    """Каких настроек не хватает. Нужно, чтобы ошибка называла причину.

    Имена — как в secrets.json и в облачных секретах: владелец видит, что
    именно дописать, а не общее «не настроено».
    """
    out = []
    if not C.GITHUB_TOKEN:
        out.append("github_token")
    if not C.GITHUB_REPO:
        out.append("github_repo")
    return out


def configured() -> bool:
    """Обмен настроен? Без токена и репозитория работаем локально."""
    return not missing()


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


SYNC_FILE = C.DATA_DIR / "sync.json"


def _remember(when: str, source: str) -> None:
    """Запомнить, когда данные реально обновлялись.

    Отдельный файл, а не время базы: в облаке pull() только что записал
    файл, и его время всегда «сейчас» — это врало бы.
    """
    try:
        C.DATA_DIR.mkdir(parents=True, exist_ok=True)
        SYNC_FILE.write_text(
            json.dumps({"updated": when, "source": source}), encoding="utf-8")
    except OSError:
        pass          # не запомнили — не страшно, покажем время базы


def _age_minutes() -> float | None:
    """Сколько минут локальной базе. None — файла нет."""
    if not C.DB_PATH.exists():
        return None
    delta = datetime.now() - datetime.fromtimestamp(C.DB_PATH.stat().st_mtime)
    return delta.total_seconds() / 60


def _commit_time() -> str | None:
    """Когда файл изменён в GitHub — по-настоящему, а не по часам облака.

    Contents API времени не отдаёт (проверено: ключа commit в ответе нет),
    поэтому отдельный запрос к истории файла. Один запрос раз в 15 минут.
    """
    import requests

    url = f"{API}/repos/{C.GITHUB_REPO}/commits"
    try:
        r = requests.get(url, headers=_headers(),
                         params={"path": f"{C.DATA_FILE}.gz", "per_page": 1},
                         timeout=TIMEOUT)
        if r.status_code == 200:
            return r.json()[0]["commit"]["committer"]["date"]
    except (requests.RequestException, KeyError, IndexError, ValueError):
        pass
    return None


def pull(force: bool = False) -> dict:
    """Забрать снимок из репозитория, если локальный старее допустимого.

    Успех:  {"ok": True, "updated": "...", "skipped": bool}
    Отказ:  {"ok": False, "reason": "..."}
    """
    if not configured():
        return {"ok": False, "reason": "обмен не настроен"}

    age = _age_minutes()
    if not force and age is not None and age < C.DATA_MAX_AGE_MIN:
        return {"ok": True, "skipped": True, "updated": _known_time()}

    import requests

    try:
        r = requests.get(_url(), headers=_headers(), timeout=TIMEOUT)
    except requests.RequestException as e:
        return {"ok": False, "reason": f"нет связи с GitHub: {e}"}

    if r.status_code == 404:
        return {"ok": False, "reason": "в репозитории нет файла с базой"}
    if r.status_code in (401, 403):
        # Код и первые знаки ключа — чтобы понять, где расхождение:
        # компьютер и облако читают разные секреты. Сам ключ не печатаем.
        return {"ok": False,
                "reason": f"GitHub не пускает: проверьте токен и доступ "
                          f"к репозиторию (код {r.status_code}, "
                          f"ключ {_fingerprint()}, "
                          f"репозиторий {C.GITHUB_REPO})"}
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

    # Время берём из GitHub: оно говорит, когда данные были на компьютере,
    # а не когда облако успело их скачать.
    when = _commit_time() or datetime.now().isoformat()
    _remember(when, "pull")
    return {"ok": True, "skipped": False, "updated": when, "size": len(data)}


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

    when = datetime.now().isoformat()
    _remember(when, "push")
    return {"ok": True, "size_raw": len(raw), "size_packed": len(packed),
            "ratio": round(len(packed) / len(raw), 2) if raw else 0,
            "updated": when}


def _known_time() -> str | None:
    """Когда данные обновлялись в последний раз — по памяти обмена."""
    try:
        return json.loads(SYNC_FILE.read_text(encoding="utf-8")).get("updated")
    except (OSError, ValueError):
        return None


def status() -> dict:
    """Что показать в боковой панели: когда данные и откуда.

    Время — из data/sync.json, а не с диска: на диске облака всегда «сейчас»,
    потому что файл только что скачан.
    """
    when = _known_time()
    if not when and C.DB_PATH.exists():
        when = datetime.fromtimestamp(C.DB_PATH.stat().st_mtime).isoformat()

    age = None
    if when:
        try:
            # GitHub отдаёт время в UTC с «Z» (2026-12-14T08:38:28Z), а часы
            # на компьютере — в местном поясе. Сравнивать можно только
            # приведя оба к UTC, иначе TypeError: naive vs aware.
            stamp = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                stamp = stamp.astimezone().replace(tzinfo=None)
            age = (datetime.now() - stamp).total_seconds() / 60
        except (ValueError, TypeError):
            age = None

    return {
        "configured": configured(),
        "age_min": None if age is None else round(age, 1),
        "fresh": age is not None and age < C.DATA_MAX_AGE_MIN,
        "updated": when,
    }
