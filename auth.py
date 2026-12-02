"""Staff accounts: argon2id hashing, lockout, audit log."""
from __future__ import annotations

import json
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import func, select

from db import AuditLog, User, utcnow

_ph = PasswordHasher()
MAX_FAILED = 5
LOCK_FOR = timedelta(minutes=15)
MIN_PASSWORD = 8


def hash_password(plain: str) -> str:
    return _ph.hash(plain)


def verify_password(stored: str, plain: str) -> bool:
    try:
        return _ph.verify(stored, plain)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def audit(s, actor: str, role: str | None, action: str, target: str = "", detail=None) -> None:
    s.add(AuditLog(ts=utcnow(), actor=actor or "unknown", role=role, action=action, target=target[:160],
                   detail=json.dumps(detail) if isinstance(detail, (dict, list)) else detail))


GENERIC_FAIL = ("Wrong username or password, or the account is temporarily locked after too many attempts. "
                "Try again in 15 minutes or ask the admin.")
_DUMMY_HASH = _ph.hash("timing-equaliser-not-a-password")


def is_locked(u: User) -> bool:
    return bool(u.locked_until and u.locked_until > utcnow())


def authenticate(s, username: str, password: str) -> tuple[User | None, str]:
    """Same message for unknown user, wrong password, locked or disabled (no account enumeration),
    and an argon2 verify on every path so response time doesn't reveal which usernames exist."""
    username = (username or "").strip()
    u = s.scalar(select(User).where(func.lower(User.username) == username.lower()))
    if u is None:
        verify_password(_DUMMY_HASH, password or "")
        audit(s, (username or "?")[:60], None, "login.failure", detail="unknown user")
        return None, GENERIC_FAIL
    ok = verify_password(u.password_hash, password or "")
    now = utcnow()
    if not u.active:
        audit(s, u.full_name, u.role, "login.failure", detail="disabled")
        return None, GENERIC_FAIL
    if is_locked(u):
        audit(s, u.full_name, u.role, "login.failure", detail="locked")
        return None, GENERIC_FAIL
    if not ok:
        u.failed_attempts = (u.failed_attempts or 0) + 1
        audit(s, u.full_name, u.role, "login.failure", detail=f"attempt {u.failed_attempts}")
        if u.failed_attempts >= MAX_FAILED:
            u.locked_until = now + LOCK_FOR
            u.failed_attempts = 0
            audit(s, u.full_name, u.role, "account.locked", detail=f"{int(LOCK_FOR.total_seconds() // 60)} min")
        return None, GENERIC_FAIL
    u.failed_attempts = 0
    u.locked_until = None
    u.last_login_at = utcnow()
    audit(s, u.full_name, u.role, "login.success")
    return u, ""


_COMMON = {
    "password", "password1", "password12", "password123", "passw0rd", "12345678", "123456789", "1234567890",
    "11111111", "00000000", "87654321", "qwerty123", "qwertyuiop", "1q2w3e4r", "abc12345", "abcd1234",
    "iloveyou", "letmein1", "welcome1", "welcome123", "admin123", "administrator", "changeme", "football",
    "sunshine", "princess", "trustno1", "athletics", "athletics1", "tntathletics", "tnt12345", "tntacademy",
    "qatar123", "qatar2026", "doha2026", "doha1234", "demo1234", "coach123", "coaching", "training",
}


def password_problem(pw: str, username: str = "", name: str = "") -> str | None:
    """Return why a password is too weak, or None if it's acceptable."""
    pw = pw or ""
    low = pw.lower()
    if len(pw) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if low in _COMMON or low.rstrip("!.1") in _COMMON:
        return "That password is too common. Pick something less guessable."
    if len(set(pw)) <= 2:
        return "Use a mix of characters."
    for part in [username] + (name or "").split():
        if part and len(part) >= 3 and part.lower() in low:
            return "Don't include your name or username in the password."
    return None


def create_user(s, username: str, full_name: str, role: str, password: str, coach_id=None, is_sample=False) -> User:
    problem = None if is_sample else password_problem(password, username, full_name)
    if problem:
        raise ValueError(problem)
    if s.scalar(select(User.id).where(func.lower(User.username) == username.strip().lower())):
        raise ValueError("That username is taken.")
    u = User(username=username.strip(), full_name=full_name.strip(), role=role, coach_id=coach_id,
             password_hash=hash_password(password), is_sample=is_sample)
    s.add(u)
    s.flush()
    return u


def temp_password() -> str:
    """Readable one-time password, e.g. tnt-K7QM4X (no 0/O/1/I)."""
    import secrets
    return "tnt-" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))


def unique_username(s, name: str) -> str:
    base = "".join(ch for ch in (name.split()[0] if name.split() else "coach").lower() if ch.isalnum()) or "coach"
    u, n = base, 1
    while s.scalar(select(User.id).where(func.lower(User.username) == u)):
        n += 1
        u = f"{base}{n}"
    return u


def add_coach_with_login(s, name: str, login: bool = True, role: str = "coach"):
    """Create (or reuse) a coach profile and, optionally, a login with a temporary password.
    Returns (coach, username or None, temp password or None)."""
    from db import Coach
    name = name.strip()
    coach = s.scalar(select(Coach).where(func.lower(Coach.name) == name.lower()))
    if coach is None:
        coach = Coach(name=name, active=True)
        s.add(coach)
        s.flush()
    if not login or s.scalar(select(User.id).where(User.coach_id == coach.id)):
        return coach, None, None
    pw = temp_password()
    u = create_user(s, unique_username(s, name), name, role, pw, coach_id=coach.id)
    u.must_change_password = True
    return coach, u.username, pw


def user_count(s) -> int:
    return s.scalar(select(func.count()).select_from(User)) or 0
