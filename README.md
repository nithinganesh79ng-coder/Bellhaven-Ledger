# Bellhaven Ledger
**Sales Operations Analyst assessment | Nithin Ganesh**

A deterministic, human-reviewed CRM reconciliation pipeline for Bellhaven Senior Living. The daily job is GET-only; a separate review application records decisions and performs explicitly authorized API changes.

## Verified assessment outcome (December 10, 2026)

| Metric | Result |
|---|---:|
| Website facilities matched to unique active Bellhaven CRM accounts | 35/35 |
| Human decisions | 29/29 |
| Successful write proposals / investigation-only / rejected | 27 / 1 / 1 |
| Verified API operations | 35 (6 POST, 29 PATCH) |
| CRM inventory | 122 → 128 |
| Existing accounts modified / deleted | 29 / 0 |
| Duplicate / change-of-ownership links | 7 / 2 |
| Contacts preserved | 68/68 |
| Lifetime revenue preserved | $3,986,250 |
| Outstanding AR preserved | $67,400 |
| Financial variance / unexpected changes / unresolved execution exceptions | $0 / 0 / 0 |
| Fresh live daily reruns | 2/2; no new pending proposals, no CRM writes |

The baseline includes one pre-existing inactive candidate-created schema-probe account, excluded from matching and left unchanged. Results above were verified in the original Colab assessment run. The portable executor and UI were extracted from that notebook; the portable executor is separately tested against synthetic fixtures, and its live-write path has not been re-executed against the already-corrected assessment CRM. Do not repeat completed writes just to demonstrate them.

## Architecture

```text
Official website (homepage + paginated directory + About + details)
    + CRM account/contact GET endpoints
             ↓
    completeness validation, normalized entity matching
             ↓
    deterministic business rules and evidence fingerprints
             ↓
    persistent SQLite proposal / decision / operation / audit ledger
             ↓
    human review (approve / reject) → explicit execution authorization
             ↓
    fresh evidence + stale-record checks → POST / PATCH → GET verification
```

The daily scheduler ends at the ledger; it has no CRM-write permission in code. Existing decisions are retained when proposals disappear from the current queue. The UI offers an all-history filter. See `ASSESSMENT_WRITEUP.md` for matching decisions, AI usage and limitations.

## Files

- `bellhaven_daily_sync.py`: tested live GET-only crawler, entity matching, proposal engine, SQLite schema and registration.
- `bellhaven_executor.py`: extracted approved-write executor; fresh snapshot comparison, operation journal, verification and fail-closed handling. `execute_reviewed` is the intended entry point.
- `review_app.py`: stable HTML-based ipywidgets review interface (no output-clearing callbacks).
- `Review.ipynb`: clean launcher, with no stored results or secrets.
- `run_daily_sync.py`, `cron.example`, `SCHEDULING.md`: persistent daily scheduler and setup.
- `test_reconciliation.py`, `test_scheduler.py`: synthetic offline tests.
- `assessment_summary.json`: aggregate verified results, not raw CRM records.

## Local setup (macOS/Linux, Python 3.10+)

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest -v test_reconciliation test_scheduler
umask 077
mkdir -p data
chmod 700 data
```

**Resume the submitted assessment:** copy the privately supplied final SQLite backup into `data/bellhaven_ledger.sqlite3`. Do not overwrite a working ledger. The candidate retains the private backup and audit archive separately; they are not part of this source-only package. The CRM sandbox already contains the verified changes.

**Start a new workspace instead:** explicitly create a ledger and run the GET-only sync with the authorized workspace token. Never initialize a new ledger in place of a missing backup when continuing an existing workspace.

```sh
.venv/bin/python -c "from bellhaven_daily_sync import initialize_ledger; initialize_ledger('data/bellhaven_ledger.sqlite3')"
```

Supply the API token using the environment variable `BELLHAVEN_API_TOKEN` or a private file `data/api_token` with permissions `0600` (see scheduling instructions). Never commit or screen-record the token. Then run:

```sh
.venv/bin/python run_daily_sync.py --db data/bellhaven_ledger.sqlite3 --token-file data/api_token --preview
.venv/bin/python run_daily_sync.py --db data/bellhaven_ledger.sqlite3 --token-file data/api_token
.venv/bin/jupyter lab Review.ipynb
```

Run the launcher notebook's cell to open the reviewer. By default, CRM execution is disabled. To enable execution for a genuinely pending case, intentionally set `ENABLE_LIVE_WRITES = True` in the launcher and supply the token via the hidden prompt. Review evidence and proposed operations, enter your name and rationale, approve or reject; an approval by itself does not write to CRM. Only a subsequent explicit execution authorization allows the executor to run. Investigation-only resolutions have zero API operations. Run only one reviewer process against a ledger at a time. Do not reconfigure a live notebook with a different ledger while its old widgets remain active; restart the kernel first.

## Google Colab

Extract the source ZIP into a new private project directory in Colab. Upload the private final ledger separately and point `DB_PATH` in `Review.ipynb` at it, or import `review_app` from the extracted project and call `configure(db_path, enable_writes=False)`. Enable Colab custom widget manager if needed. The existing assessment notebook can also be used to show the actual prior approvals and operation journal. Colab disk is temporary; download a private SQLite backup before disconnecting. Do not use Colab as an always-on cron host.

## Daily schedule

See `SCHEDULING.md`. Cron configuration runs at 06:00 host-local time on a persistent, running host. Scheduling configuration and wrapper tests are supplied; the job was not installed on the candidate's laptop. The underlying sync was exercised twice live in Colab using a copied ledger, with no CRM mutations. A sleeping/offline laptop can miss jobs.

## Guardrails and known limitations

- GET-only sync, no automatic approval; native financial fields cannot appear in write payloads. No DELETE or merge requests.
- SQLite decision fingerprints suppress unchanged decisions; a changed discrepancy can generate a new review item. Current source data must match the approved evidence before execution. Stale approvals or uncertain failures require manual investigation; no automatic reset/retry is provided.
- CHOW POST and PATCH are separate requests, not an atomic CRM transaction. If interrupted, inspect the operation journal and actual CRM before taking further action. The scheduler and portable executor share an OS advisory lock; independent API clients are not locked. There is still a small time-of-check/time-of-use window without server-side conditional writes.
- Website identity evidence is not independent proof of a billing address or ownership transfer. Sandusky remains an investigation-only exception. Kettering's survivor is a documented reviewer choice.
- Multiple care offerings are extracted; the CRM has a single care-type field, so the original scalar care type is retained when compatible and source offerings are available in evidence. Administrator/phone information is corroboration, not a CRM-contact update request.
- All raw exports, credentials, historical notebook outputs and SQLite backups must remain private. This source-only package includes the assessment endpoint and a narrowly scoped exclusion for the inactive schema-probe record.
