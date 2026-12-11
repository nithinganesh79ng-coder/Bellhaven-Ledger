"""Human-approved CRM executor, extracted from the verified notebook.
No writes occur at import. Use execute_reviewed with explicit authorization.
"""
import copy
import json
import fcntl
import re
from pathlib import Path
import requests
import bellhaven_daily_sync as daily
from bellhaven_daily_sync import (
    DB_PATH, API_BASE, REQUIRED_FIELDS, financial_values, requires_chow,
    physical_address_key, normalize_city, normalize_state, normalize_street,
    normalize_name, normalize_phone, nonempty_equal, ledger_connection,
    log_audit_event, utc_now, serialize_json, load_proposal, get_review_queue,
    fetch_all_crm_accounts,
)
CRM_NATIVE_FIELDS = frozenset(REQUIRED_FIELDS)
DERIVED_ANALYTICAL_FIELDS = {"name_norm", "street_norm", "city_norm", "state_norm", "zip_norm", "phone_norm", "is_po_box", "address_key", "is_corporate_parent", "is_schema_probe"}

def verify_original_account(expected, actual):

    if expected is None:
        raise ValueError("Missing expected account snapshot.")

    unknown_fields = (
        set(expected)
        - CRM_NATIVE_FIELDS
        - DERIVED_ANALYTICAL_FIELDS
    )

    if unknown_fields:
        raise RuntimeError(
            f"Unrecognized snapshot fields: {unknown_fields}"
        )

    missing_expected = (
        CRM_NATIVE_FIELDS - set(expected)
    )

    missing_actual = (
        CRM_NATIVE_FIELDS - set(actual)
    )

    if missing_expected or missing_actual:

        raise RuntimeError(
            "Incomplete CRM snapshot. "
            f"Expected missing: {missing_expected}. "
            f"Actual missing: {missing_actual}."
        )

    differences = sorted([
        field
        for field in CRM_NATIVE_FIELDS
        if expected[field] != actual[field]
    ])

    if differences:

        raise RuntimeError(
            "Stale CRM evidence. Changed fields: "
            + ", ".join(differences)
        )

WRITABLE_ACCOUNT_FIELDS = {
    "name",
    "parent_id",
    "billing_street",
    "billing_city",
    "billing_state",
    "billing_zip",
    "care_type",
    "status",
    "phone",
    "note",
    "chow_current_account",
    "duplicate_of_account"
}

VALID_ACCOUNT_STATUSES = {
    "Active",
    "Inactive",
    "Needs Review"
}

def validate_write_payload(method, payload):

    if method not in {"POST", "PATCH"}:
        raise ValueError("Unsupported write method.")

    if not payload:
        raise ValueError("Empty write payload.")

    forbidden = set(payload) - WRITABLE_ACCOUNT_FIELDS

    if forbidden:
        raise ValueError(
            f"Forbidden write fields: {forbidden}"
        )

    if (
        "status" in payload
        and payload["status"] not in VALID_ACCOUNT_STATUSES
    ):
        raise ValueError("Invalid account status.")

    if "$created_account_id" in payload.values():
        raise ValueError("Unresolved CHOW account placeholder.")

    if method == "POST":

        required = {
            "name",
            "parent_id",
            "billing_street",
            "billing_city",
            "billing_state",
            "billing_zip",
            "care_type",
            "status"
        }

        if not required.issubset(payload):
            raise ValueError("Missing required creation fields.")

        if any(not payload[field] for field in required):
            raise ValueError("Empty required creation fields.")

        if payload["parent_id"] != daily.BELLHAVEN_PARENT_ID:
            raise ValueError("Invalid new account parent.")

def unwrap_account(payload):

    if not isinstance(payload, dict):
        raise ValueError("Unexpected account response.")

    if isinstance(payload.get("data"), dict):
        return payload["data"]

    return payload

def read_live_account(account_id):

    if not re.fullmatch(r"[A-Za-z0-9]+", account_id):
        raise ValueError("Invalid account ID.")
    response = crm_session.get(
        f"{API_BASE}/accounts/{account_id}",
        timeout=30,
        allow_redirects=False
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"Account retrieval failed: HTTP "
            f"{response.status_code}"
        )

    account = unwrap_account(response.json())

    if account.get("account_id") != account_id:
        raise ValueError("Returned account ID mismatch.")

    return account

def write_live_account(method, account_id, payload):

    validate_write_payload(method, payload)

    if method == "POST":

        if account_id is not None:
            raise ValueError("POST must not target an existing ID.")

        endpoint = f"{API_BASE}/accounts"

    else:

        if not account_id or not re.fullmatch(r"[A-Za-z0-9]+", account_id):
            raise ValueError("PATCH requires an account ID.")

        endpoint = f"{API_BASE}/accounts/{account_id}"

    response = crm_session.request(
        method=method,
        url=endpoint,
        json=payload,
        timeout=30,
        allow_redirects=False
    )

    try:
        body = response.json()
    except ValueError:
        body = {}

    return response.status_code, body

def verify_patch_result(original, payload, actual):

    differences = [
        field
        for field, value in payload.items()
        if actual.get(field) != value
    ]

    if differences:
        raise RuntimeError(
            "PATCH verification failed for: "
            + ", ".join(differences)
        )

    permitted_changes = set(payload) | {"updated_at"}

    if "parent_id" in payload:
        permitted_changes.add("parent_name")

    unexpected = [
        field
        for field, value in original.items()
        if field not in permitted_changes
        and actual.get(field) != value
    ]

    if unexpected:
        raise RuntimeError(
            "Unexpected account modifications: "
            + ", ".join(unexpected)
        )

def verify_created_account(payload, actual):

    if not actual.get("account_id"):
        raise RuntimeError("Created account ID is missing.")

    differences = [
        field
        for field, value in payload.items()
        if actual.get(field) != value
    ]

    if differences:
        raise RuntimeError(
            "Created account verification failed for: "
            + ", ".join(differences)
        )

    revenue, ar = financial_values(actual)

    if revenue != 0 or ar != 0:
        raise RuntimeError(
            "New account unexpectedly contains financial history."
        )

def preflight_validate(proposal, list_accounts):

    current_accounts = {
        account["account_id"]: account
        for account in list_accounts()
    }

    parent = current_accounts.get(daily.BELLHAVEN_PARENT_ID)

    if not parent or parent["status"] != "Active":
        raise RuntimeError("Bellhaven parent is unavailable.")

    # Validate every existing account targeted by a write.
    for operation in proposal["operations"]:

        if operation["method"] != "PATCH":
            continue

        account_id = operation["account_id"]

        if account_id not in current_accounts:
            raise RuntimeError("Target account no longer exists.")

        current = current_accounts[account_id]

        verify_original_account(
            operation["expected_account"],
            current
        )

        payload = operation["payload"]

        if (
            "parent_id" in payload
            and payload["parent_id"] != current["parent_id"]
            and requires_chow(current)
        ):
            raise RuntimeError("Unsafe direct reparenting blocked.")

        if payload.get("status") == "Inactive":

            revenue, ar = financial_values(current)

            if revenue > 0 or ar > 0:
                raise RuntimeError(
                    "Financially protected account cannot "
                    "be inactivated."
                )

            if current.get("chow_current_account"):
                raise RuntimeError(
                    "Historical CHOW account cannot be inactivated."
                )

            survivor_id = payload.get("duplicate_of_account")

            if not survivor_id or survivor_id == account_id:
                raise RuntimeError("Invalid duplicate survivor.")

            survivor = current_accounts.get(survivor_id)

            if not survivor or survivor["status"] != "Active":
                raise RuntimeError("Duplicate survivor is unavailable.")

    # Revalidate additional evidence accounts, including
    # duplicate survivors that require no PATCH.
    evidence_fields = {
        "crm_name": "name",
        "crm_street": "billing_street",
        "crm_city": "billing_city",
        "crm_state": "billing_state",
        "crm_zip": "billing_zip",
        "parent_name": "parent_name",
        "status": "status",
        "lifetime_revenue": "lifetime_revenue",
        "outstanding_ar": "outstanding_ar"
    }

    for candidate in proposal["evidence"].get(
        "crm_candidates", []
    ):

        current = current_accounts.get(
            candidate["account_id"]
        )

        if current is None:
            raise RuntimeError("Supporting account no longer exists.")

        for evidence_field, crm_field in evidence_fields.items():

            if candidate[evidence_field] != current.get(crm_field):
                raise RuntimeError(
                    "Supporting account evidence is stale."
                )

    # Detect newly appearing address or identity candidates.
    slug = proposal["facility_slug"]

    if slug:

        facility = daily.FACILITY_LOOKUP[slug]

        known_ids = {
            candidate["account_id"]
            for candidate in proposal["evidence"].get(
                "crm_candidates", []
            )
        }

        for account in current_accounts.values():

            if account["account_id"] in known_ids:
                continue

            if account.get("duplicate_of_account"):
                continue

            if account.get("chow_current_account"):
                continue

            address_key = physical_address_key(
                account["billing_street"],
                account["billing_city"],
                account["billing_state"],
                account["billing_zip"]
            )

            same_location = (
                normalize_city(account["billing_city"])
                == facility["city_norm"]
                and normalize_state(account["billing_state"])
                == facility["state_norm"]
            )

            street_match = nonempty_equal(
                normalize_street(account["billing_street"]),
                facility["street_norm"]
            )

            name_match = nonempty_equal(
                normalize_name(account["name"]),
                facility["name_norm"]
            )

            phone_match = nonempty_equal(
                normalize_phone(account["phone"]),
                facility["phone_norm"]
            )

            if (
                address_key == facility["address_key"]
                or (
                    same_location
                    and (street_match or name_match or phone_match)
                )
            ):
                raise RuntimeError(
                    "New matching candidate detected: "
                    + account["account_id"]
                )

    if proposal["action"] == "CHOW":

        operations = proposal["operations"]

        if len(operations) != 2:
            raise RuntimeError("Invalid CHOW operation sequence.")

        if operations[0]["method"] != "POST":
            raise RuntimeError("CHOW successor creation missing.")

        historical = operations[1]

        if historical["method"] != "PATCH":
            raise RuntimeError("CHOW linkage missing.")

        if historical["payload"] != {
            "chow_current_account": "$created_account_id"
        }:
            raise RuntimeError(
                "Historical account protection violated."
            )

        original = current_accounts[
            historical["account_id"]
        ]

        if not requires_chow(original):
            raise RuntimeError("CHOW financial condition changed.")

        if original.get("chow_current_account"):
            raise RuntimeError("Existing CHOW successor detected.")

def claim_execution(proposal_id, db_path):

    with ledger_connection(db_path) as connection:

        connection.execute("BEGIN IMMEDIATE")

        row = connection.execute(
            """
            SELECT *
            FROM proposals
            WHERE proposal_id = ?
            """,
            (proposal_id,)
        ).fetchone()

        if row is None:
            raise ValueError("Proposal not found.")

        if row["decision_status"] != "APPROVED":
            raise PermissionError(
                "Only approved proposals may execute."
            )

        if not row["is_current"]:
            raise RuntimeError("Proposal is no longer current.")

        if row["execution_status"] != "NOT_EXECUTED":
            raise RuntimeError(
                "Repeated or uncertain execution blocked."
            )

        connection.execute(
            """
            UPDATE proposals
            SET execution_status = 'IN_PROGRESS'
            WHERE proposal_id = ?
            """,
            (proposal_id,)
        )

        log_audit_event(
            connection,
            proposal_id,
            "EXECUTION_STARTED",
            row["reviewed_by"]
        )

        return json.loads(row["proposal_json"])

def finalize_execution(
    proposal_id,
    status,
    db_path,
    error=None
):

    with ledger_connection(db_path) as connection:

        connection.execute(
            """
            UPDATE proposals
            SET
                execution_status = ?,
                execution_error = ?,
                executed_at = ?
            WHERE proposal_id = ?
            """,
            (
                status,
                error,
                utc_now(),
                proposal_id
            )
        )

        log_audit_event(
            connection,
            proposal_id,
            f"EXECUTION_{status}",
            "SYSTEM",
            {"error": error}
        )

def _execute_approved_proposal(
    proposal_id,
    db_path=DB_PATH,
    *,
    read_account=read_live_account,
    list_accounts=fetch_all_crm_accounts,
    write_account=write_live_account,
    source_check=None
):

    proposal = claim_execution(
        proposal_id,
        db_path
    )

    operations = proposal["operations"]

    if not operations:

        finalize_execution(
            proposal_id,
            "NO_WRITE",
            db_path
        )

        return {
            "status": "NO_WRITE",
            "verified_operations": 0
        }

    created_account_id = None
    verified_count = 0
    operation_started = False
    active_index = None

    try:

        # Revalidate evidence before any write.
        if source_check is None:
            raise RuntimeError("Fresh source validation required.")
        source_check(proposal)

        preflight_validate(
            proposal,
            list_accounts
        )

        for index, operation in enumerate(operations):

            active_index = index
            operation_started = False

            method = operation["method"]
            account_id = operation["account_id"]

            payload = copy.deepcopy(
                operation["payload"]
            )

            # Resolve CHOW successor reference.
            for field, value in payload.items():

                if value == "$created_account_id":

                    if not created_account_id:
                        raise RuntimeError(
                            "CHOW successor has not been created."
                        )

                    payload[field] = created_account_id

            validate_write_payload(method, payload)

            original = None

            if method == "PATCH":

                original = read_account(account_id)

                verify_original_account(
                    operation["expected_account"],
                    original
                )

                if payload.get("status") == "Inactive":

                    survivor = read_account(
                        payload["duplicate_of_account"]
                    )

                    if (
                        survivor["status"] != "Active"
                        or survivor["parent_id"]
                        != daily.BELLHAVEN_PARENT_ID
                    ):
                        raise RuntimeError(
                            "Duplicate survivor is not a "
                            "current Bellhaven account."
                        )

            # Persist operation intent before sending request.
            with ledger_connection(db_path) as connection:

                connection.execute(
                    """
                    UPDATE operation_log
                    SET
                        operation_status = 'STARTED',
                        resolved_payload_json = ?,
                        started_at = ?
                    WHERE proposal_id = ?
                    AND operation_index = ?
                    """,
                    (
                        serialize_json(payload),
                        utc_now(),
                        proposal_id,
                        index
                    )
                )

            operation_started = True

            response_status, response_body = write_account(
                method,
                account_id,
                payload
            )

            with ledger_connection(db_path) as connection:

                connection.execute(
                    """
                    UPDATE operation_log
                    SET response_status = ?
                    WHERE proposal_id = ?
                    AND operation_index = ?
                    """,
                    (
                        response_status,
                        proposal_id,
                        index
                    )
                )

            expected_status = (
                201 if method == "POST" else 200
            )

            if response_status != expected_status:
                raise RuntimeError(
                    f"{method} returned HTTP {response_status}. "
                    "Manual reconciliation required."
                )

            if method == "POST":

                created = unwrap_account(response_body)

                created_account_id = created.get(
                    "account_id"
                )

                if not created_account_id:
                    raise RuntimeError(
                        "POST succeeded but returned no account ID."
                    )

                # Persist returned ID before further API requests.
                with ledger_connection(db_path) as connection:

                    connection.execute(
                        """
                        UPDATE proposals
                        SET created_account_id = ?
                        WHERE proposal_id = ?
                        """,
                        (
                            created_account_id,
                            proposal_id
                        )
                    )

                    connection.execute(
                        """
                        UPDATE operation_log
                        SET result_account_id = ?
                        WHERE proposal_id = ?
                        AND operation_index = ?
                        """,
                        (
                            created_account_id,
                            proposal_id,
                            index
                        )
                    )

                actual = read_account(created_account_id)

                verify_created_account(
                    payload,
                    actual
                )

                result_id = created_account_id

            else:

                actual = read_account(account_id)

                verify_patch_result(
                    original,
                    payload,
                    actual
                )

                result_id = account_id

            # Mark operation complete only after GET verification.
            with ledger_connection(db_path) as connection:

                connection.execute(
                    """
                    UPDATE operation_log
                    SET
                        operation_status = 'VERIFIED',
                        result_account_id = ?,
                        completed_at = ?
                    WHERE proposal_id = ?
                    AND operation_index = ?
                    """,
                    (
                        result_id,
                        utc_now(),
                        proposal_id,
                        index
                    )
                )

                log_audit_event(
                    connection,
                    proposal_id,
                    "OPERATION_VERIFIED",
                    "SYSTEM",
                    {
                        "operation_index": index,
                        "method": method,
                        "account_id": result_id,
                        "http_status": response_status
                    }
                )

            verified_count += 1
            operation_started = False

        finalize_execution(
            proposal_id,
            "SUCCEEDED",
            db_path
        )

        return {
            "status": "SUCCEEDED",
            "verified_operations": verified_count,
            "created_account_id": created_account_id
        }

    except Exception as error:

        error_message = str(error)

        if operation_started:

            final_status = "UNCERTAIN"

            with ledger_connection(db_path) as connection:

                connection.execute(
                    """
                    UPDATE operation_log
                    SET
                        operation_status = 'UNCERTAIN',
                        error_message = ?
                    WHERE proposal_id = ?
                    AND operation_index = ?
                    """,
                    (
                        error_message,
                        proposal_id,
                        active_index
                    )
                )

        elif verified_count > 0:

            final_status = "PARTIAL"

        else:

            final_status = "FAILED"

        finalize_execution(
            proposal_id,
            final_status,
            db_path,
            error_message
        )

        return {
            "status": final_status,
            "verified_operations": verified_count,
            "created_account_id": created_account_id,
            "error": error_message
        }

def execute_reviewed(proposal_id, token, db_path=DB_PATH, *, authorized=False):
    """Acquire the scheduler's lock, verify fresh evidence, execute one approval.

    A changed proposal is blocked; an uncertain write is never retried.
    No-write investigations also require a fresh snapshot.
    """
    global crm_session
    if authorized is not True:
        raise PermissionError('Explicit execution authorization required.')
    if not token or not token.strip():
        raise ValueError('API token required.')
    db = Path(db_path).expanduser().resolve()
    if not db.is_file():
        raise FileNotFoundError('Ledger missing.')
    with open(str(db) + '.sync.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        queue = get_review_queue(db)
        if queue['execution_status'].isin(['FAILED','PARTIAL','UNCERTAIN','IN_PROGRESS']).any():
            raise RuntimeError('Resolve previous execution exceptions first.')
        record = load_proposal(proposal_id, db)
        if record['decision_status'] != 'APPROVED' or record['execution_status'] != 'NOT_EXECUTED' or not record['is_current']:
            raise PermissionError('Only a current, unexecuted approval may execute.')
        snapshot = daily.build_snapshot(token)
        candidates = [p for p in snapshot['proposals'] if p['proposal_id'] == proposal_id]
        if len(candidates) != 1 or candidates[0] != record['proposal']:
            raise RuntimeError('Approved evidence changed. Stop and reconcile manually; do not execute stale proposals.')
        def check(proposal):
            if proposal != candidates[0]:
                raise RuntimeError('Approved proposal changed during execution.')
        # Explicitly use the fresh listing and a separate authenticated session for writes.
        with requests.Session() as crm_session:
            crm_session.headers.update({'Authorization': 'Bearer '+token.strip(), 'Accept':'application/json'})
            return _execute_approved_proposal(proposal_id, db, read_account=read_live_account,
                list_accounts=lambda: snapshot['accounts'], write_account=write_live_account, source_check=check)
