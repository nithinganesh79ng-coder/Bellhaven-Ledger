# Bellhaven Ledger — assessment write-up

## Approach

I approached the problem as CRM reconciliation rather than a bulk data-cleaning exercise. My priority was to establish the identity of each facility before applying a name, ownership or financial-history correction. I used Python and SQLite to build a repeatable, evidence-based process rather than relying on a one-time spreadsheet edit.

The extraction reconciled the homepage's advertised 35 facilities against 34 directory entries and one homepage-only facility, Findlay. Each detail page supplied the facility name, physical address, care offerings, administrator and public phone. I also retrieved the CRM through validated pagination, including contacts, and used the About page to corroborate the Harborview and Cedar Trail acquisition relationships. The CRM baseline contained 122 records, including one inactive candidate-created schema probe; the probe was excluded from matching and left untouched.

I normalized address abbreviations, ZIP codes, phone numbers, punctuation and names. The original run compared 35 website locations against 115 eligible CRM records (4,025 potential comparisons), retained 41 candidate relationships, and used exact physical address and compatible care as stronger signals than name similarity alone. Phone, administrator, ownership and contact evidence supported survivor selection. Geographic name conflicts and uncertain identities were retained in the review evidence rather than silently matched.

## Business rules and human review

The pipeline produced 29 proposals, with nine facilities requiring no initial correction. It recorded every approval and rejection with a reviewer, reason and evidence fingerprint. Approvals and execution authorization were separate controls. The operation journal captured the intended payload before the API request, followed by response status and GET verification. I verified that unauthorized fields, especially historical revenue and AR, could not be changed.

For CHOW, both positive historical revenue and outstanding AR required creation of a new successor account under Bellhaven, with the original account retained under its former parent and only its CHOW pointer updated. Marietta and Tiffin preserved $135,250 in lifetime revenue and $16,200 in AR. Direct reparenting was used when the SOP's joint financial condition was not satisfied. Duplicate accounts were inactivated and linked to the selected survivor rather than deleted or merged.

Three judgment calls were deliberately recorded. Ashtabula's PO Box was retained because the public physical operating address does not necessarily replace the billing address. Kettering had three equivalent zero-balance candidates; I selected the unassigned survivor to preserve both former acquisition records, explicitly acknowledging that the evidence did not identify a unique preferred survivor. Sandusky was absent from the website and shared an address with a Millstone account, but an ownership transfer was unconfirmed. With $130,000 historical revenue and $5,200 AR, I approved investigation only and made no CRM writes. Alliance and Coldwater were flagged Needs Review, without inferring divestiture.

## Results and repeatability

The final live audit verified 35/35 unique active website-facility matches, 29/29 decisions, 27 successfully executed proposals, one approved no-write investigation, and one rejection. All 35 approved API operations were verified (6 POST and 29 PATCH), 122 original accounts and 68 contacts were preserved, and the CRM contained 128 accounts. Seven duplicate links and two CHOW links were independently verified. Total lifetime revenue remained $3,986,250, and AR remained $67,400: zero financial variance and zero unexpected account changes or deletions.

I tested the daily GET-only pipeline twice against fresh live data using an isolated copy of the final ledger. Both runs found 128 accounts, 35 facilities and 68 contacts. Both recognized the two previously decided exceptions without inserting a new pending proposal or making a CRM write. The daily job is configured for 06:00 local time via cron, with persistent SQLite state and a private token. It is a supplied scheduling configuration, not an assertion of an installed, always-on deployment.

## AI usage

I used AI assistance extensively for planning, generating Python/SQL and widget code, debugging, regression-test design, code extraction, packaging and drafting documentation. I also consulted other AI tools during early solution exploration. I ran the notebook, inspected intermediate outputs, reviewed the proposals and recorded the human decisions, performed the approved execution actions, and checked the live CRM and reconciliation results. I used deterministic matching and explicit business rules for the operational pipeline rather than relying on an LLM to make or automatically execute ownership decisions. The final source package uses no paid LLM API or inference key.

## What I would build next

I would add a reliable hosted scheduler with alerting, stronger evidence versioning at field level, verified billing-address provenance, and a formal ownership-investigation queue. I would also add more fixture-based tests for changed source data and partial CHOW failures, role-based authorization, a manual exception-recovery workflow and server-side idempotency or conditional writes where supported. The current implementation already journals intent before execution and stops on uncertain results; a transactional CRM API would further reduce the risk of a multi-request partial change.

The reusable daily sync was live-tested; the portable review UI is extracted from the stable Colab application, and the portable executor has separate offline synthetic tests. The portable UI's local-browser behavior and the cron job's host deployment still require environment-specific verification. I would not create or undo real CRM records purely to demonstrate a workflow after a successful reconciliation.
