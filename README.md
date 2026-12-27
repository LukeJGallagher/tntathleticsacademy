# TNT Athletics Academy: Roll Call

Attendance, bookings, sick/injury tracking and session-block payments for a single-venue athletics academy.
Replaces paper roll sheets and the nightly re-keying of attendance.

| Who | Signs in with | Sees |
|---|---|---|
| Admin / owner | username + password | Everything: payments, reminders, reports, schedule, staff logins, backup |
| Coach | username + password | Attendance, bookings, athletes and sick list for **their own sessions only** |
| Parent | 6-character family code | Book, cancel, waitlist, report sickness, sessions left / next payment |

## Run locally

```bash
pip install -r requirements.txt
streamlit run app.py          # http://localhost:8501
python tests/smoke_test.py    # every page × every role, plus key flows
```

With no `DATABASE_URL` the app uses `rollcall.db` (SQLite) and runs in **demo mode**: fictional sample data loads
on first start and the sign-in page lists the demo logins (`admin` / `demo1234`, coaches `tom`, `nadia`, `ahmed`,
parent codes `DEMO01`, `DEMO02`).

## Put the demo online (free, ~10 minutes): Streamlit Community Cloud

1. share.streamlit.io → **Create app** → pick this repo, branch `main`, file `app.py`.
2. Advanced settings → Secrets: `DEMO_MODE = "1"` (nothing else needed for a demo).
3. Deploy, then send the tester the URL.

SQLite on Streamlit Cloud resets when the app restarts. That suits a demo. For real use, add a database (below).

## Real use

Set these secrets (Streamlit Cloud: App → Settings → Secrets; VPS: `.streamlit/secrets.toml`):

```toml
DATABASE_URL = "..."   # see options below
DEMO_MODE = "0"        # first visit then asks you to create the admin account
```

**Option A: Supabase (managed Postgres, free tier, works with Streamlit Cloud).**
Supabase → New project → Connect → *Session pooler* URI →
`DATABASE_URL = "postgresql://postgres.REF:PASSWORD@aws-0-REGION.pooler.supabase.com:5432/postgres"`.
Tables are created automatically. Daily backups are included on paid plans; otherwise use the in-app backup.

**Option B: Hostinger VPS + MySQL.** Hostinger *shared/web* hosting can't run Streamlit; it needs a VPS.
1. hPanel → create MySQL database + user.
2. VPS (Ubuntu): `git clone`, `python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt`.
3. `DATABASE_URL = "mysql+pymysql://USER:PASS@localhost:3306/DBNAME"` in `.streamlit/secrets.toml`.
4. systemd service: `streamlit run app.py --server.port 8501 --server.address 127.0.0.1`.
5. nginx reverse proxy with WebSocket upgrade headers, then `certbot --nginx` for HTTPS.
6. Nightly backup: `scripts/backup_mysql.sh` via cron (instructions inside; keeps 30 days, optional rclone copy).

Then set **Settings → Club → App web address** so the family-code WhatsApp message includes the booking link.

## Payments workflow

1. **Payments → Upcoming**: everyone due in the next 30/60/90 days, expected income per week (from each
   athlete's last block), CSV export.
2. **Create payment request** per family: one reference (e.g. `TNT-7KQ2MX`) covering all children.
   Reminders automatically include the reference, or the online pay link when SkipCash is on.
3. **Payments → Requests**: mark paid as Cash / Transfer, which creates every child's block in one go.
   With SkipCash on: *Check payment* (or *Check SkipCash for payments*) settles paid links automatically.
4. **Payments → Import**: upload a SkipCash or bank CSV/Excel export, map the columns once; rows whose
   reference matches an open request (and amount matches) are marked paid.

**Switching on SkipCash**: add `SKIPCASH_ENV`, `SKIPCASH_CLIENT_ID`, `SKIPCASH_KEY_ID`, `SKIPCASH_KEY_SECRET`
to secrets (see `secrets.toml.example`). `gateway.py` holds the whole integration and is **untested against a
real SkipCash account**: verify the endpoints, signing and status codes with sandbox keys before going live.
Instant confirmation via webhook needs a small receiver outside Streamlit (Supabase Edge Function or a VPS
endpoint); until then use *Check payment* or Import.

## Backups

- **In the app:** Settings → Backup → download a ZIP of every table; restore replaces everything (one transaction).
- **On a VPS:** `scripts/backup_mysql.sh` nightly `mysqldump`, 30-day retention.
- Backups contain personal and medical data: store them privately.

## Key rules

- **Coming by default:** regular group members are coming unless they cancel or are on the sick list.
- **Unconfirmed** bookings don't hold a place; marking the athlete Present/Late confirms them.
- **Payment block** = start date → end date, N sessions. *Used* = Present + Late (+ Absent if that toggle is on).
- **Sick / Excused never use a paid session** and (by default) push the block end date to the athlete's next
  scheduled session, capped at 4 weeks and never into a prepaid next block. Admin can also add credit sessions or
  extra days per block.
- **Next payment date** = first scheduled session after the paid sessions run out, or the day after the block ends,
  whichever is sooner.
- **Families** share a code: one booking login, one payment covering several children, one WhatsApp reminder.
- **Check-in prompt:** anyone with no attendance for 14 days (not on the sick list) appears on the Overview with a
  pre-filled "is everything OK?" WhatsApp message.

## Security

- First admin on a real database needs the `SETUP_TOKEN` secret. Demo mode (sample data + public demo
  logins) only runs with `DEMO_MODE = "1"` and can never be loaded into a real deployment.
- Forgotten admin password: sign-in page → *Forgot your password?* → enter `SETUP_TOKEN`, username and a new
  password (5 wrong codes per address in 10 minutes blocks it; every attempt with a wrong code and every reset is
  audited). Keep the token long, random and private: whoever has it can take over an admin login.
- Supabase: the app enables RLS and revokes the public API roles on every start; also switch off the Data API.
- Staff passwords: argon2id; common passwords and ones containing the name/username refused; temporary
  passwords must be changed before anything else opens. 5 failed attempts locks the account for 15 minutes
  (admin can unlock); per-address throttles on staff sign-in and family codes; one error message for every
  failure, with constant-time handling of unknown usernames.
- Coaches: own sessions only, attendance edits within ±7 days, every change and make-up add is audited.
- User-entered text is escaped on screen and in PDFs; CSV/Excel exports neutralise formula cells; every
  download is audited. Backups exclude sign-in tokens; restore signs everyone out and keeps the audit log.
- Parents see a privacy notice (Settings → Club); admins can delete an athlete and all their data on request.
- Visitors never see error details (`showErrorDetails = "none"`).
- Sessions are server-side (cookie holds a random token; only its SHA-256 is stored), 2 h idle / 12 h max,
  revoked on sign-out, account disable or password reset.
- Coach scope is applied in the database queries, not just hidden in the UI.
- Append-only audit log: sign-ins, payments, exports, backups, staff and settings changes.
- Parents' family codes are a PIN, not an account. Re-issue a code from the athlete's Family tab if it leaks.

## Files

```
app.py          navigation + role guard
db.py           models, engine, settings, column migrator
logic.py        rosters, bookings/waitlist, attendance, health, fee engine, reminders, reports
auth.py         passwords, lockout, audit
backup.py       ZIP backup / restore
sample.py       fictional demo data
ui.py           brand CSS, hero, tabs, sessions/cookies
views/          one module per page
scripts/        backup_mysql.sh
tests/          smoke_test.py, screenshots.py
```
