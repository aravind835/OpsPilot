# Sandbox: collections service

A deliberately small stand-in for a production collections platform. OpsPilot reaches it only
through authorised, mostly read-only integrations (logs, read-only SQL, service API, config, code,
test runner) and never edits it directly. Fixes are made in throw-away workspace copies and reach
this "production" copy only when an engineer approves the pull request.

| Module | Purpose | Planted condition |
|---|---|---|
| `app/dashboard.py` | Daily "Total collected" tile | **Bug**: sums every payment status; business rule BR-002 says only `SETTLED` counts |
| `app/finance.py` | Finance settlement (books of record) | Correct; used as reference |
| `app/dialer.py` + `config/dialer.json` | Calling-window check | **Intentional**: 08:00–19:00 per compliance rule BR-001 |
| `app/whatsapp.py` + `config/whatsapp.json` | Reminder messages | **Misconfiguration**: `payment_reminder` template edited on 8 Dec and pending provider approval |
| `app/reports.py` | On-screen daily report | No export exists (feature/enhancement requests) |

```
python seed.py                         # builds data/collections.db and logs/app.log
python -m unittest discover -s tests   # the dashboard tests fail until the bug is fixed
python -m app.api dashboard.summary '{"day": "2026-12-10"}'
```
