# Daily scheduling — Bellhaven Ledger

The scheduler runs the tested GET-only reconciliation module once per day, using a persistent SQLite ledger. It registers proposals; it does not approve or execute them. This example assumes macOS/Linux, Python 3.10+ and a host that is running at 06:00 local time. It is a configuration, not an installed or continuously running service. A sleeping/offline laptop may miss a run; cron does not backfill missed jobs. Use an always-on host for reliable production scheduling.

## One-time setup

Extract the files into a private project directory. Open Terminal in that directory. Replace the backup path in the following example with the actual location of your downloaded final SQLite backup. Do not overwrite an existing working ledger.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
umask 077
mkdir -p data
chmod 700 data
cp -n ~/Downloads/Bellhaven_Ledger_FINAL.sqlite3 data/bellhaven_ledger.sqlite3
chmod 600 data/bellhaven_ledger.sqlite3
```

Create `data/api_token` locally with a text editor, containing only the API token (no quotes, prefix, or key name). Set `chmod 600 data/api_token`. Never commit the token, database, raw audit export or logs. For an empty new deployment, explicitly initialize a ledger via the module rather than silently substituting one for a missing backup.

## Manual validation

```sh
.venv/bin/python run_daily_sync.py --db data/bellhaven_ledger.sqlite3 --token-file data/api_token --preview
.venv/bin/python run_daily_sync.py --db data/bellhaven_ledger.sqlite3 --token-file data/api_token
```

Preview does not register proposals. A normal run updates only SQLite and never writes to CRM. A run blocks if the ledger contains unresolved approved or uncertain executions. Multiple scheduled runs against the same DB are guarded by an OS advisory lock; the portable approved-write executor uses the same lock; unrelated clients are not locked. Avoid simultaneous review/execution and scheduled sync; the ledger additionally checks unresolved execution inside its registration transaction. Use one review operator at a time. A new run can change which proposals are current without erasing previous decisions. Review new proposals in the review app using the same database.

## Install cron (optional for assessment; configuration supplied)

Open `cron.example` and replace the example absolute paths with the actual project path. Avoid paths containing literal `%` or newline characters in crontab. Run `crontab -e` and add the configured line, retaining any unrelated jobs. Confirm with `crontab -l`. Logs are written to `data/daily_sync.log`; monitor failures and rotate logs in longer deployments. Remove the added line to disable scheduling.

The candidate's live Colab test executed the underlying sync twice against isolated copies of the final ledger: both runs found 35 website facilities, 128 accounts and 68 contacts, retained 29 decisions, detected two previously decided exceptions, inserted no new proposals and performed no CRM writes. The cron runner itself is tested offline; actual host scheduling is not asserted.
