"""Вход в приложение по паролю.

Пароль лежит в секретах (secrets.json на своём компьютере, st.secrets в
облаке) и в коде его нет. Если пароль не задан — приложение открыто: так
оно ведёт себя на своём компьютере, где вход не нужен.
"""
from __future__ import annotations

import hmac

import streamlit as st

import config as C

# Сколько неверных попыток до паузы. Простая защита от перебора.
MAX_TRIES = 5
KEY_OK = "auth_ok"
KEY_TRIES = "auth_tries"


def enabled() -> bool:
    """Вход включён только если пароль задан."""
    return bool(C.APP_PASSWORD)


def _secret_ok(given: str) -> bool:
    """Сравнение без утечки по времени: hmac.compare_digest, а не ==."""
    return hmac.compare_digest(str(given).encode("utf-8"),
                               str(C.APP_PASSWORD).encode("utf-8"))


def require() -> None:
    """Показать вход и остановить страницу, пока пароль не введён.

    Вызывается из streamlit_app.py до создания меню: пока входа нет,
    ни одна страница не отрисуется.
    """
    if not enabled():
        return

    if st.session_state.get(KEY_OK):
        return

    st.title("Пульт")
    st.caption("Вход в приложение")

    tries = int(st.session_state.get(KEY_TRIES) or 0)
    if tries >= MAX_TRIES:
        st.error("Слишком много неверных попыток. Перезагрузите страницу "
                 "и попробуйте снова.")
        st.stop()

    with st.form("login", border=False):
        pwd = st.text_input("Пароль", type="password",
                            autocomplete="current-password")
        ok = st.form_submit_button("Войти", type="primary")

    if ok:
        if _secret_ok(pwd):
            st.session_state[KEY_OK] = True
            st.session_state[KEY_TRIES] = 0
            st.rerun()
        else:
            st.session_state[KEY_TRIES] = tries + 1
            left = MAX_TRIES - (tries + 1)
            st.error(f"Неверный пароль. Осталось попыток: {left}.")

    st.stop()


def logout_button() -> None:
    """Кнопка выхода в боковой панели — только когда вход включён."""
    if not enabled():
        return
    if st.button("Выйти", icon=":material/logout:", width="stretch"):
        st.session_state.pop(KEY_OK, None)
        st.session_state.pop(KEY_TRIES, None)
        st.rerun()
