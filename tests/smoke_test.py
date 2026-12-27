"""Smoke test: every page renders for every role on a fresh demo database, plus key flows.
Run from the rollcall folder:  python tests/smoke_test.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp()) / "smoke.db"
os.environ["DATABASE_URL"] = f"sqlite:///{TMP.as_posix()}"
os.environ["DEMO_MODE"] = "1"
os.environ["ROLLCALL_TEST"] = "1"

from streamlit.testing.v1 import AppTest  # noqa: E402

FAIL = []


def check(at, label):
    errs = [e.value for e in at.exception]
    if errs:
        FAIL.append(label)
        print(f"FAIL {label}:\n  " + "\n  ".join(str(e)[:1500] for e in errs))
    else:
        print(f"ok   {label}")


def page(module: str, user: dict | None = None, parent: str | None = None, state: dict | None = None):
    def script(module, user, parent, state, root):
        import sys
        sys.path.insert(0, root)
        import importlib
        import streamlit as st
        import ui
        ui.inject_css()
        st.session_state["_test_user"] = user
        if parent:
            st.session_state["parent_code"] = parent
        for k, v in (state or {}).items():
            st.session_state.setdefault(k, v)
        importlib.import_module(f"views.{module}").render()
    at = AppTest.from_function(script, args=(module, user, parent, state, str(ROOT)), default_timeout=60)
    return at


# 1. Landing + demo auto-seed + admin login through the real app
at = AppTest.from_file("app.py", default_timeout=60).run()
check(at, "landing (app.py)")
at.text_input(key="li_user").input("admin")
at.text_input(key="li_pass").input("demo1234")
at.button[0].click().run()  # sign-in run: cookie written, page asks the browser to reload
at.run()                     # the reload (AppTest has no browser; session_state carries the token)
check(at, "admin sign-in → overview")
assert any("Overview" in m.value for m in at.title), [t.value for t in at.title]

bad = AppTest.from_file("app.py", default_timeout=60).run()
bad.text_input(key="li_user").input("admin")
bad.text_input(key="li_pass").input("wrong")
bad.button[0].click().run()
assert any("Wrong username" in e.value for e in bad.error), "bad password should error"
print("ok   wrong password rejected")

import db  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

with db.session() as s:
    admin = s.scalar(select(db.User).where(db.User.username == "admin"))
    tom = s.scalar(select(db.User).where(db.User.username == "tom"))
    ADMIN = {"id": admin.id, "username": "admin", "name": admin.full_name, "role": "admin", "coach_id": None}
    TOM = {"id": tom.id, "username": "tom", "name": tom.full_name, "role": "coach", "coach_id": tom.coach_id}
    first_ath = s.scalar(select(db.Athlete.id).where(db.Athlete.programme == "7–12 years"))

# 2. Every page, admin
for mod in ["overview", "attendance", "athletes", "health", "schedule", "bookings", "payments", "reports", "settings"]:
    at = page(mod, ADMIN).run()
    check(at, f"admin · {mod}")

# athlete profile open
at = page("athletes", ADMIN, state={"ath_open": first_ath}).run()
check(at, "admin · athlete profile")

# payments sub-views
for tab in ["Record payment", "Reminders", "History"]:
    at = page("payments", ADMIN, state={"pay_tab": tab}).run()
    check(at, f"admin · payments/{tab}")

# 3. Coach pages + scope
for mod in ["attendance", "myschedule", "account"]:
    at = page(mod, TOM).run()
    check(at, f"coach · {mod}")
for mod in ["payments", "overview", "athletes", "bookings", "health", "schedule", "reports", "settings"]:
    at = page(mod, TOM).run()
    assert at.error and "Only the admin" in at.error[0].value, f"coach must be blocked from {mod}"
print("ok   coach blocked from payments, overview, athletes, bookings, health, schedule, reports, settings")

# 4. Attendance: mark, re-render shows it, "mark the rest" fills the roster
# (AppTest can't drive a segmented control while others are unset, so marks go through the callback's function.)
import logic  # noqa: E402
with db.session() as s:
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    sess = logic.list_sessions(s, TOM, cfg, weekday=d.weekday())
    if sess:
        r = logic.day_roster(s, sess[0], d)
        logic.set_mark(s, d, sess[0].id, r["attending"][0][0].id, "L", "test")
        n = logic.mark_rest_present(s, d, sess[0], "test")
        marks = logic.marks_for(s, d, sess[0].id)
        expected = len(r["attending"]) + len(r["sick"])
        assert len(marks) == expected, (len(marks), expected)
        print(f"ok   attendance marked {len(marks)}/{expected} (rest-present filled {n}, {len(r['sick'])} sick)")
at = page("attendance", TOM).run()
check(at, "coach · attendance after marking")

# 5. Parent booking page with a family code
at = page("book", None, parent="DEMO01").run()
check(at, "parent · book")
assert any(b.label in ("Book", "Join waitlist", "Can't make it") for b in at.button), "parent sees session actions"
with db.session() as s:
    cfg = db.get_settings(s)
    kid = logic.family_athletes(s, "DEMO01")[0]
    _, n = logic.report_health(s, kid.id, "Illness", "test fever", logic.today(cfg), None, by="Parent", source="parent")
    print(f"ok   parent sickness report cancelled {n} session(s) today")
at = page("book", None, parent="DEMO01").run()
check(at, "parent · book after sickness report")

# 5b. Booking states: sick regulars drop off "coming", unconfirmed don't hold a place, marking present confirms
import datetime as _dt  # noqa: E402
with db.session() as s:
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    sess = [x for x in logic.list_sessions(s, ADMIN, cfg) if "Ages 7–12" in x.label][0]
    nd = d + _dt.timedelta(days=(sess.weekday - d.weekday()) % 7 or 7)
    r0 = logic.day_roster(s, sess, nd)
    victim = r0["attending"][0][0]
    s.add(db.HealthEvent(athlete_id=victim.id, kind="Illness", start_date=nd - _dt.timedelta(days=1),
                         expected_return=nd + _dt.timedelta(days=3)))
    s.flush()
    r1 = logic.day_roster(s, sess, nd)
    assert victim.id in {a.id for a, _ in r1["sick"]} and r1["spots"] == r0["spots"] + 1
    outsider = s.scalar(select(db.Athlete).where(db.Athlete.programme == "3–6 years"))
    assert logic.book(s, outsider.id, sess.id, nd, kind="trial", confirmed=False) == "pending"
    r2 = logic.day_roster(s, sess, nd)
    assert r2["spots"] == r1["spots"] and outsider.id in {a.id for a, _ in r2["pending"]}
    logic.set_mark(s, nd, sess.id, outsider.id, "P", "test")
    r3 = logic.day_roster(s, sess, nd)
    assert outsider.id in {a.id for a, _ in r3["attending"]}
    print("ok   sick regular frees a place; unconfirmed holds none; present confirms")

# 6. Record a payment (single) through the logic layer, then balances again
import logic  # noqa: E402
with db.session() as s:
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    a = s.get(db.Athlete, first_ath)
    before = logic.athlete_finance(s, a, d, cfg)["next_due"]
    logic.record_payment(s, a.id, d, 8, 2, 480, "Cash", True, cfg)
    after = logic.athlete_finance(s, a, d, cfg)["next_due"]
    print(f"ok   payment stacks: next due {before} → {after}")
    assert after is None or before is None or after > before

# 6b. Payment requests: upcoming forecast → request → paid creates one block per child
with db.session() as s:
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    ups = logic.upcoming(s, logic.list_athletes(s, ADMIN, cfg), d, cfg, 30)
    fam = next(r for r in ups if len(r["kids"]) > 1 and not r["request"])
    req = logic.create_request(s, [(a, i) for a, _, i in fam["kids"]], fam["due"], cfg, "test")
    before = {a.id: len(a.blocks) for a, *_ in fam["kids"]}
    blocks = logic.settle_request(s, req, d, "Cash", cfg)
    assert req.status == "paid" and len(blocks) == len(fam["kids"])
    assert all(len(s.get(db.Athlete, aid).blocks) == n + 1 for aid, n in before.items())
    assert logic.settle_request(s, req, d, "Cash", cfg) == []  # idempotent
    print(f"ok   payment request {req.reference}: {len(blocks)} blocks, {len(ups)} families upcoming")

# 6c. Repeating sessions: Thu + Fri for 20 weeks
with db.session() as s:
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    start = d + _dt.timedelta(days=(3 - d.weekday()) % 7 or 7)  # next Thursday
    kid = s.scalar(select(db.Athlete).where(db.Athlete.programme == "7–12 years"))
    made = logic.create_series(s, "Term sprint squad", [3, 4], "17:00", "18:00", None, 10, True, start, 20, [kid.id])
    assert len(made) == 2 and made[0].series and made[0].series == made[1].series
    assert sum(logic.occurrences(x) for x in made) == 40, [logic.occurrences(x) for x in made]
    thu, fri = sorted(made, key=lambda x: x.weekday)
    assert thu.runs_on(start) and not thu.runs_on(start - _dt.timedelta(days=7))
    last_thu = start + _dt.timedelta(weeks=19)
    assert thu.runs_on(last_thu) and not thu.runs_on(last_thu + _dt.timedelta(days=7))
    assert thu.id in {x.id for x in logic.list_sessions(s, ADMIN, cfg, on=start)}
    assert thu.id not in {x.id for x in logic.list_sessions(s, ADMIN, cfg, on=last_thu + _dt.timedelta(days=7))}
    assert kid.id in {a.id for a, _ in logic.day_roster(s, thu, start)["attending"]}
    assert logic.day_roster(s, thu, last_thu + _dt.timedelta(days=7))["attending"] == []
    other = s.scalar(select(db.Athlete).where(db.Athlete.programme == "3–6 years"))
    assert logic.book(s, other.id, thu.id, start - _dt.timedelta(days=7)) == "wrong_day"
    print("ok   Thu+Fri × 20 weeks = 40 dates; nothing outside the term")
    s.rollback()

# 6d. Sessions-attended report between two dates matches a direct count, includes zero-attendance athletes
with db.session() as s:
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    a0, a1 = d - _dt.timedelta(days=28), d - _dt.timedelta(days=8)
    athletes = logic.list_athletes(s, ADMIN, cfg)
    rep = logic.sessions_attended(s, athletes, a0, a1)
    direct = s.scalar(select(func.count()).select_from(db.Attendance).where(
        db.Attendance.date >= a0, db.Attendance.date <= a1, db.Attendance.status.in_(["P", "L"]),
        db.Attendance.athlete_id.in_([a.id for a in athletes])))
    assert len(rep) == len(athletes) and int(rep["Attended"].sum()) == direct, (int(rep["Attended"].sum()), direct)
    print(f"ok   sessions-attended report {a0}→{a1}: {direct} sessions across {len(rep)} athletes")
    log = logic.attendance_df(s, a0, a1)
    grid = logic.register(log)
    assert int(grid["Attended"].sum()) == int(log["Code"].isin(["P", "L"]).sum())
    one = rep.iloc[0]
    assert len([x for x in one["Dates attended"].split(", ") if x]) == one["Attended"]
    who = one["Athlete"]
print("ok   register grid and per-athlete dates agree with the counts")

# 6e. Age categories, athlete PDF, coach password change
cfg = {"categories": "3–6 years\n7–12 years\n13+ years"}
assert [logic.category_for_age(x, cfg) for x in (3, 6, 7, 12, 13, 40, 2)] == \
    ["3–6 years", "3–6 years", "7–12 years", "7–12 years", "13+ years", "13+ years", None]
import pdfs  # noqa: E402
with db.session() as s:
    c2 = db.get_settings(s)
    log = logic.attendance_df(s, d - _dt.timedelta(days=42), d)
    who = log["Athlete"].iloc[0]
    pdf = pdfs.athlete_statement(c2["club_name"], who, "7–12 years", d - _dt.timedelta(days=42), d,
                                 log[log["Athlete"] == who][["Date", "Session", "Status", "Recorded by"]].to_dict("records"))
assert pdf[:4] == b"%PDF" and len(pdf) > 3000
if os.environ.get("SMOKE_PDF_OUT"):
    Path(os.environ["SMOKE_PDF_OUT"]).write_bytes(pdf)
print(f"ok   categories by age; PDF statement for {who} ({len(pdf) // 1024} KB)")
at = page("account", TOM, state={"acc_current": "demo1234", "acc_new": "newpass123", "acc_again": "newpass123"}).run()
check(at, "coach · my account")
for st_ in ({"rp_tab": "Register"}, {"rp_who": who}):
    at = page("reports", ADMIN, state=st_).run()
    check(at, f"admin · reports {st_}")

# 6f. Security guardrails (Dec 2026)
import pandas as pd  # noqa: E402
import auth  # noqa: E402
import ui  # noqa: E402
evil = "Fever ![x](http://evil.example/p.png) [click](http://evil.example) <script>alert(1)</script>"
safe = ui.md(evil)
assert "](" not in safe.replace("\\]\\(", "") and "<script>" not in safe, safe
assert "<script>" not in ui.h("<script>") and "&lt;script&gt;" in ui.h("<script>")
exp = ui.safe_export(pd.DataFrame({"Athlete": ["=HYPERLINK(\"http://x\")", "+1", "Normal", "@SUM(A1)"], "n": [1, 2, 3, 4]}))
assert list(exp["Athlete"]) == ["'=HYPERLINK(\"http://x\")", "'+1", "Normal", "'@SUM(A1)"]
assert auth.password_problem("password1") and auth.password_problem("brendan2026", "brendan")
assert auth.password_problem("short") and auth.password_problem("aaaaaaaaaa")
assert auth.password_problem("Kx9!track-Doha", "brendan", "Brendan Tammo") is None
_prev = os.environ.pop("DEMO_MODE")
assert ui.demo_mode() is False, "demo mode must be off unless DEMO_MODE=1"
os.environ["DEMO_MODE"] = _prev
with db.session() as s:
    victim = s.scalar(select(db.Athlete).where(db.Athlete.is_sample.is_(True)))
    vid = victim.id
    counts = logic.delete_athlete(s, vid)
    assert s.get(db.Athlete, vid) is None
    assert not s.scalar(select(func.count()).select_from(db.Attendance).where(db.Attendance.athlete_id == vid))
    s.rollback()
print(f"ok   guardrails: markdown/html escaping, formula-safe exports, password rules, demo off by default, "
      f"delete athlete ({sum(counts.values())} linked rows)")

# 6g. Dec 2026 security audit fixes
import backup  # noqa: E402
with db.session() as s:
    # same message for unknown user and wrong password (no enumeration)
    _, m1 = auth.authenticate(s, "nobody-here", "x")
    _, m2 = auth.authenticate(s, "tom", "definitely-wrong")
    assert m1 == m2 == auth.GENERIC_FAIL
    # lock, then admin unlock really unlocks
    for _ in range(auth.MAX_FAILED):
        auth.authenticate(s, "nadia", "wrong-password")
    nadia = s.scalar(select(db.User).where(db.User.username == "nadia"))
    assert auth.is_locked(nadia)
    nadia.failed_attempts, nadia.locked_until = 0, None
    assert not auth.is_locked(nadia)
    # backups never contain sign-in tokens; restore keeps the audit log and signs everyone out
    z = backup.make_backup(s)
    assert "staff_sessions" not in backup.read_manifest(z)["tables"]
    n_audit = s.scalar(select(func.count()).select_from(db.AuditLog))
    s.add(db.StaffSession(token_hash="x" * 64, user_id=nadia.id))
    s.flush()
    backup.restore_backup(s, z)
    assert s.scalar(select(func.count()).select_from(db.AuditLog)) >= n_audit
    assert s.scalar(select(func.count()).select_from(db.StaffSession)) == 0
    # parents can only undo a real cancellation
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    sess = [x for x in logic.list_sessions(s, ADMIN, cfg) if x.athletes][0]
    nd = d + _dt.timedelta(days=(sess.weekday - d.weekday()) % 7 or 7)
    kid = sess.athletes[0]
    assert logic.reinstate(s, kid.id, sess.id, nd, staff=False) == "none"
    s.rollback()
print("ok   audit fixes: uniform login errors, unlock works, backups exclude sessions, restore keeps audit, waitlist")

# 7. Regression tests for the Nov 2026 code audit
import auth  # noqa: E402
import backup  # noqa: E402
import ui  # noqa: E402

# 7.1 sign-in after creating a user in the same flow (first-run admin) must not deadlock
with db.session() as s:
    uid = auth.create_user(s, "owner2", "Owner Two", "admin", "longpassword1").id
ui.sign_in(uid)
print("ok   audit#1 sign-in after user creation")

with db.session() as s:
    cfg = db.get_settings(s)
    d = logic.today(cfg)
    a = s.scalar(select(db.Athlete).where(db.Athlete.programme == "7–12 years", db.Athlete.active.is_(True)))
    sess = [x for x in a.sessions if x.active][0]
    past = d - _dt.timedelta(days=(d.weekday() - sess.weekday) % 7 or 7)
    # 7.2 a sickness cancellation never overwrites a mark the coach recorded
    logic.set_mark(s, past, sess.id, a.id, "P", "coach")
    logic.cancel(s, a.id, sess.id, past, reason="Sick", source="parent")
    assert logic.marks_for(s, past, sess.id)[a.id] == "P"
    print("ok   audit#3 cancel keeps coach's Present mark")
    # 7.3 open-ended sickness stops removing the child from rosters after a week
    ev = db.HealthEvent(athlete_id=a.id, kind="Illness", start_date=d - _dt.timedelta(days=10))
    s.add(ev)
    s.flush()
    assert a.id in logic.out_on(s, d) and a.id not in logic.out_on(s, d, for_roster=True)
    s.delete(ev)
    print("ok   audit#5 open-ended sickness expires from rosters")
    # 7.4 backup without users / without an admin is refused, data untouched
    z = backup.make_backup(s)
    import io, json, zipfile  # noqa: E401,E402
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(z)) as zin, zipfile.ZipFile(buf, "w") as zout:
        for n in zin.namelist():
            if n == "users.json":
                zout.writestr(n, json.dumps([]))
            else:
                zout.writestr(n, zin.read(n))
    try:
        backup.restore_backup(s, buf.getvalue())
        raise AssertionError("restore without admin should fail")
    except ValueError:
        pass
    print("ok   audit#4 restore without an admin refused")
    # 7.5 coach can't see a one-off make-up athlete outside the ±14 day window
    tom_cfg = dict(cfg)
    toto = s.scalar(select(db.Athlete).where(db.Athlete.programme == "3–6 years"))
    vis_before = logic.visible_athlete_ids(s, TOM, tom_cfg)
    s.add(db.Booking(date=d - _dt.timedelta(days=40), session_id=logic.list_sessions(s, TOM, tom_cfg)[0].id,
                     athlete_id=toto.id, status="booked", kind="makeup"))
    s.flush()
    assert toto.id not in logic.visible_athlete_ids(s, TOM, tom_cfg) or toto.id in vis_before
    print("ok   audit#2 old make-up booking doesn't grant coach visibility")
    s.rollback()

# 8. Forgotten admin password, from the sign-in page
def try_reset(token, username, new="Kx9!track-Doha", again=None):
    at = AppTest.from_file("app.py", default_timeout=60).run()
    at.text_input(key="rs_token").input(token)
    at.text_input(key="rs_user").input(username)
    at.text_input(key="rs_new").input(new)
    at.text_input(key="rs_again").input(new if again is None else again)
    next(b for b in at.button if b.label == "Reset password and sign in").click().run()
    check(at, f"password reset form ({username})")
    return at


def owner_ok(pw):
    with db.session() as s:
        return auth.verify_password(s.scalar(select(db.User.password_hash).where(db.User.username == "owner2")), pw)


os.environ.pop("SETUP_TOKEN", None)
at = AppTest.from_file("app.py", default_timeout=60).run()
assert not any(b.label == "Reset password and sign in" for b in at.button), "no token configured → no reset form"
os.environ["SETUP_TOKEN"] = "smoke-setup-token"
at = try_reset("wrong", "owner2")
assert any("setup code" in e.value for e in at.error) and owner_ok("longpassword1")
at = try_reset("smoke-setup-token", "tom")
assert any("owner2" in e.value for e in at.error), "coach refused; admin usernames shown to the code holder"
at = try_reset("smoke-setup-token", "owner2", again="different-1")
assert any("match" in e.value for e in at.error) and owner_ok("longpassword1")
with db.session() as s:
    o = s.scalar(select(db.User).where(db.User.username == "owner2"))
    o.locked_until = db.utcnow() + auth.LOCK_FOR
    old = [x.id for x in s.scalars(select(db.StaffSession).where(db.StaffSession.user_id == o.id,
                                                                db.StaffSession.revoked_at.is_(None)))]
assert old
at = try_reset("smoke-setup-token", "OWNER2")
assert at.session_state["auth"]["token"] and owner_ok("Kx9!track-Doha")
with db.session() as s:
    assert not auth.is_locked(s.scalar(select(db.User).where(db.User.username == "owner2")))
    assert all(s.get(db.StaffSession, i).revoked_at for i in old)
for _ in range(5):
    at = try_reset("wrong", "owner2")
at = try_reset("smoke-setup-token", "owner2", new="Another9!track")
assert any("Too many attempts" in e.value for e in at.error) and not owner_ok("Another9!track")
os.environ.pop("SETUP_TOKEN")
print("ok   admin password reset: needs the setup code, admins only, unlocks, ends old sessions, throttled")

print("\nALL PASSED" if not FAIL else f"\n{len(FAIL)} FAILED: {FAIL}")
sys.exit(1 if FAIL else 0)
