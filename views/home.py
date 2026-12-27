"""Landing page: staff sign in, parent family code, first-run admin setup."""
import hmac
from datetime import datetime, timedelta

import streamlit as st
from sqlalchemy import select

import auth
import db
import logic
import sample
import ui
from db import User

MAX_PARENT_TRIES = 10


# Guessing throttles, shared across all browser sessions on this server process.
# Per visitor IP (st.context.ip_address) with a higher global ceiling as a backstop.
_FAILS: dict[str, list[datetime]] = {}
WINDOW = timedelta(minutes=10)
PER_IP_MAX = {"staff": 10, "code": 10, "reset": 5}
GLOBAL_MAX = {"staff": 60, "code": 40, "reset": 20}


def _ip() -> str:
    try:
        return st.context.ip_address or "unknown"
    except Exception:
        return "unknown"


def _blocked(kind: str) -> bool:
    now = datetime.now()
    for k in list(_FAILS):
        _FAILS[k] = [t for t in _FAILS[k] if now - t < WINDOW]
    return (len(_FAILS.get(f"{kind}:{_ip()}", [])) >= PER_IP_MAX[kind]
            or len(_FAILS.get(f"{kind}:*", [])) >= GLOBAL_MAX[kind])


def _fail(kind: str) -> None:
    now = datetime.now()
    _FAILS.setdefault(f"{kind}:{_ip()}", []).append(now)
    _FAILS.setdefault(f"{kind}:*", []).append(now)


def _staff_login():
    if _blocked("staff"):
        st.session_state["login_error"] = "Too many failed sign-ins. Please wait 10 minutes and try again."
        with db.session() as s:
            auth.audit(s, (st.session_state.get("li_user") or "?")[:60], None, "login.throttled", _ip())
        return
    with db.session() as s:
        u, msg = auth.authenticate(s, st.session_state.get("li_user", ""), st.session_state.get("li_pass", ""))
        uid = u.id if u else None
    if uid:  # after commit, so the session row can reference the user
        ui.sign_in(uid)
    else:
        _fail("staff")
        st.session_state["login_error"] = msg


def _parent_login():
    tries = st.session_state.get("parent_tries", 0)
    if tries >= MAX_PARENT_TRIES or _blocked("code"):
        st.session_state["parent_error"] = "Too many attempts. Please wait a few minutes or contact the academy."
        return
    code = (st.session_state.get("pc_code") or "").strip().upper()
    with db.session() as s:
        kids = logic.family_athletes(s, code)
    if kids:
        if st.session_state.get("auth") or ui._cookie_token():
            ui.sign_out()  # a parent code on a staff browser ends the staff session
        st.session_state["parent_code"] = code
    else:
        _fail("code")
        st.session_state["parent_tries"] = tries + 1
        st.session_state["parent_error"] = "That code wasn't recognised. Check the message from the academy."


def _setup_token() -> str | None:
    """On a real (non-SQLite) database the first-admin form needs SETUP_TOKEN from the app's secrets,
    so nobody who finds the URL before the owner can create the admin. Local SQLite needs none."""
    if db.database_url().startswith("sqlite"):
        return None
    return db.secret("SETUP_TOKEN") or ""


def _create_admin():
    g = st.session_state.get
    token = _setup_token()
    if token is not None:
        if not token or not hmac.compare_digest(token.encode(), (g("fa_token") or "").strip().encode()):
            _fail("staff")
            st.session_state["setup_error"] = "That setup code isn't right."
            return
    if g("fa_pass") != g("fa_pass2"):
        st.session_state["setup_error"] = "Passwords don't match."
        return
    try:
        with db.session() as s:
            if auth.user_count(s):  # someone beat us to it
                return
            if not (g("fa_user") or "").strip():
                st.session_state["setup_error"] = "Choose a username."
                return
            u = auth.create_user(s, g("fa_user"), g("fa_name") or "Admin", "admin", g("fa_pass") or "")
            auth.audit(s, u.full_name, "admin", "user.create", u.username, "first-run admin")
            uid = u.id
    except ValueError as e:
        st.session_state["setup_error"] = str(e)
        return
    ui.sign_in(uid)


def _reset_admin():
    """Forgotten admin password: the SETUP_TOKEN secret proves ownership. Admin logins only; with no token
    configured there is no reset (unlike first-run setup, which local SQLite allows without one)."""
    g = st.session_state.get
    if _blocked("reset"):
        st.session_state["reset_error"] = "Too many attempts. Please wait 10 minutes and try again."
        return
    token = (db.secret("SETUP_TOKEN") or "").strip()
    username = (g("rs_user") or "").strip()
    if not token or not hmac.compare_digest(token.encode(), (g("rs_token") or "").strip().encode()):
        _fail("reset")
        with db.session() as s:
            auth.audit(s, (username or "?")[:60], None, "password.reset_failed", detail="wrong setup code")
        st.session_state["reset_error"] = "That setup code isn't right."
        return
    new = g("rs_new") or ""
    with db.session() as s:
        admins = s.scalars(select(User).where(User.role == "admin", User.active.is_(True))).all()
        u = next((a for a in admins if a.username.lower() == username.lower()), None)
        if u is None:  # the code was right, so this is the owner: tell them the usernames
            st.session_state["reset_error"] = ("No active admin has that username. Admin usernames: "
                                               + ", ".join(ui.md(a.username) for a in admins))
            return
        if new != (g("rs_again") or ""):
            st.session_state["reset_error"] = "Passwords don't match."
            return
        if problem := auth.password_problem(new, u.username, u.full_name):
            st.session_state["reset_error"] = problem
            return
        u.password_hash = auth.hash_password(new)
        u.failed_attempts, u.locked_until, u.must_change_password = 0, None, False
        ui.revoke_user_sessions(s, u.id)
        auth.audit(s, u.full_name, u.role, "user.password_reset", u.username, "sign-in page, setup code")
        uid = u.id
    ui.sign_in(uid)  # after commit


def _forgot_password():
    with st.expander("Forgot your password?", icon=":material/lock_reset:"):
        st.markdown("**Coaches:** ask the academy admin to set you a temporary password.")
        if not db.secret("SETUP_TOKEN"):
            st.markdown("**Admin:** to reset yours here, add a `SETUP_TOKEN` (any long random phrase) to the "
                        "app's secrets, reboot the app, then come back to this page.")
            return
        st.markdown("**Admin:** enter the setup code from the app's secrets (`SETUP_TOKEN`) and a new password. "
                    "This also unlocks the account.")
        with st.form("admin_reset"):
            st.text_input("Setup code", type="password", key="rs_token", autocomplete="off")
            st.text_input("Admin username", key="rs_user", autocomplete="username")
            st.text_input(f"New password ({auth.MIN_PASSWORD}+ characters)", type="password", key="rs_new",
                          autocomplete="new-password")
            st.text_input("New password again", type="password", key="rs_again", autocomplete="new-password")
            st.form_submit_button("Reset password and sign in", type="primary", width="stretch",
                                  on_click=_reset_admin)
        if err := st.session_state.pop("reset_error", None):
            st.error(err)


def render():
    with db.session() as s:
        cfg = db.get_settings(s)
        n_users = auth.user_count(s)

    ui.hero(cfg["club_name"], cfg.get("club_tagline", "") + (f" · {cfg['venue']}" if cfg.get("venue") else ""),
            photo="hero.jpg", tall=True)
    if msg := st.session_state.pop("flash", None):
        st.info(msg)

    if n_users == 0 and not ui.demo_mode():
        token = _setup_token()
        with st.container(border=True):
            st.subheader("Set up the admin account")
            if token == "":
                st.warning("Admin setup is locked. Add a `SETUP_TOKEN` to the app's secrets (any long random "
                           "phrase), reboot, then enter it here.", icon=":material/lock:")
                return
            st.caption("First run. This account controls everything: staff logins, payments, settings.")
            with st.form("first_admin"):
                if token is not None:
                    st.text_input("Setup code (from the app's secrets)", type="password", key="fa_token")
                st.text_input("Your name", key="fa_name")
                st.text_input("Username", key="fa_user", placeholder="e.g. brendan")
                st.text_input("Password (8+ characters)", type="password", key="fa_pass")
                st.text_input("Confirm password", type="password", key="fa_pass2")
                st.form_submit_button("Create admin account", type="primary", on_click=_create_admin)
            if err := st.session_state.pop("setup_error", None):
                st.error(err)
        return

    left, right = st.columns(2, gap="large")
    with left, st.container(border=True):
        st.subheader(":material/badge: Staff")
        st.caption("Admin and coaches")
        with st.form("staff_login"):
            st.text_input("Username", key="li_user", autocomplete="username")
            st.text_input("Password", type="password", key="li_pass", autocomplete="current-password")
            st.form_submit_button("Sign in", type="primary", width="stretch", on_click=_staff_login)
        if err := st.session_state.pop("login_error", None):
            st.error(err)
        _forgot_password()

    with right,st.container(border=True):
        st.subheader(":material/family_restroom: Parents")
        st.caption("Book sessions, cancel, or tell us your child is sick")
        with st.form("parent_login"):
            st.text_input("Family code", key="pc_code", placeholder="6 characters, e.g. AB12CD", max_chars=12)
            st.form_submit_button("Continue", type="primary", width="stretch", on_click=_parent_login)
        if err := st.session_state.pop("parent_error", None):
            st.error(err)
        if cfg.get("club_phone"):
            st.caption(f"No code? WhatsApp the academy on {cfg['club_phone']}.")
        with st.expander("How we use your family's data", icon=":material/shield_person:"):
            st.caption(ui.md(cfg.get("privacy_notice")))

    with db.session() as s:
        show_demo = ui.demo_mode() and sample.has_sample(s)
    if show_demo:
        with st.expander(":material/science: Demo logins (fictional data)", expanded=True):
            st.markdown(f"""
| Who | Username | Password | What they see |
|---|---|---|---|
| Admin / owner | `admin` | `{sample.DEMO_PASSWORD}` | Everything: payments, reminders, reports, settings |
| Coach | `tom` | `{sample.DEMO_PASSWORD}` | Youth + Sports Speed sessions and athletes only |
| Coach | `nadia` | `{sample.DEMO_PASSWORD}` | ToTs sessions only |
| Coach | `ahmed` | `{sample.DEMO_PASSWORD}` | Teen & Adult + Saturday Squad only |
| Parent | family code `DEMO01` or `DEMO02` | none | Book, cancel, report sickness |
""")
