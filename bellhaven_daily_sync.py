"""Bellhaven daily reconciliation: GET-only extraction and proposal registration.
Derived from the tested assessment notebook; no historical execution cells.
Run with BELLHAVEN_API_TOKEN in the environment and a persistent SQLite path.
"""
import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import unicodedata
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
import pandas as pd
import requests
from bs4 import BeautifulSoup
from rapidfuzz import fuzz

BASE_URL = "https://analyst-assessment-production.up.railway.app"
API_BASE = BASE_URL + "/api/v1"
WEBSITE_HOST = urlparse(BASE_URL).netloc
DIRECTORY_URL = BASE_URL + "/communities"
ABOUT_URL = BASE_URL + "/about"
DB_PATH = Path("data/bellhaven_ledger.sqlite3")
REQUIRED_FIELDS = set("account_id name parent_id parent_name billing_street billing_city billing_state billing_zip care_type status phone lifetime_revenue outstanding_ar chow_current_account duplicate_of_account note created_by_candidate updated_at".split())
CONTACT_FIELDS = set("contact_id account_id name title email phone is_active created_by_candidate updated_at".split())

class ReadOnlySession(requests.Session):
    """Reject all non-GET methods even if mistakenly called by a future change."""
    def request(self, method, url, *args, **kwargs):
        if method.upper() != "GET" or urlparse(url).scheme != "https" or urlparse(url).netloc != WEBSITE_HOST:
            raise PermissionError("Daily sync permits only GET to the configured assessment host.")
        kwargs["allow_redirects"] = False
        return super().request(method, url, *args, **kwargs)

def fetch_all_crm_accounts(page_size=50):

    all_accounts = []
    seen_ids = set()

    page = 1
    expected_total = None
    total_pages = None

    print("============================================================")
    print("BELLHAVEN LEDGER - COMPLETE CRM EXTRACTION")
    print("============================================================")

    while True:

        response = crm_session.get(
            f"{API_BASE}/accounts",
            params={
                "page": page,
                "page_size": page_size
            },
            timeout=30,
            allow_redirects=False
        )

        if response.status_code != 200:
            raise RuntimeError(
                f"Page {page} failed: HTTP {response.status_code}"
            )

        payload = response.json()

        # Validate API response structure
        required_keys = {
            "data", "page", "page_size", "total"
        }

        if not isinstance(payload, dict):
            raise ValueError("Unexpected API response type.")

        if not required_keys.issubset(payload):
            raise ValueError("Required pagination fields are missing.")

        records = payload["data"]
        reported_total = payload["total"]
        returned_page_size = payload["page_size"]

        if not isinstance(records, list):
            raise ValueError("Account data is not a list.")

        if payload["page"] != page:
            raise ValueError("Unexpected page number returned.")

        if returned_page_size != page_size:
            raise ValueError("Unexpected page size returned.")

        # Establish expected inventory size
        if expected_total is None:

            expected_total = reported_total

            total_pages = math.ceil(
                expected_total / page_size
            )

            print("Reported CRM Total:", expected_total)
            print("Requested Page Size:", page_size)
            print("Expected Pages:", total_pages)
            print("------------------------------------------------------------")

        elif reported_total != expected_total:

            raise RuntimeError(
                "CRM total changed during extraction. "
                "Restart extraction for consistency."
            )

        # Validate expected record count for this page
        expected_page_records = max(
            0,
            min(
                page_size,
                expected_total - (page - 1) * page_size
            )
        )

        if len(records) != expected_page_records:
            raise ValueError(
                f"Unexpected record count on page {page}."
            )

        # Validate every account record
        for account in records:

            if not isinstance(account, dict):
                raise ValueError("Invalid account record.")

            missing_fields = REQUIRED_FIELDS - set(account.keys())

            if missing_fields:
                raise ValueError(
                    f"Missing account fields: {missing_fields}"
                )

            account_id = account["account_id"]

            if not isinstance(account_id, str) or not account_id.strip():
                raise ValueError("Missing or invalid account ID.")

            if account_id in seen_ids:
                raise ValueError(
                    f"Duplicate account ID detected: {account_id}"
                )

            seen_ids.add(account_id)
            all_accounts.append(account)

        print(
            f"Page {page}: "
            f"{len(records)} records retrieved | "
            f"Cumulative total: {len(all_accounts)}"
        )

        if page >= total_pages:
            break

        page += 1

    # Final completeness validation
    if len(all_accounts) != expected_total:

        raise ValueError(
            f"Expected {expected_total} accounts, "
            f"but retrieved {len(all_accounts)}."
        )

    if len(seen_ids) != expected_total:
        raise ValueError("Unique account count validation failed.")

    print("------------------------------------------------------------")
    print("All pages retrieved successfully.")
    print("Account ID uniqueness: PASSED")
    print("Required field validation: PASSED")
    print("Record count validation: PASSED")

    return all_accounts
def fetch_website_page(url):

    parsed = urlparse(url)

    if parsed.scheme != "https":
        raise ValueError("Only HTTPS URLs are allowed.")

    if parsed.netloc != WEBSITE_HOST:
        raise ValueError("External website URL blocked.")

    response = website_session.get(
        url,
        timeout=30,
        allow_redirects=False
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"Website request failed: HTTP {response.status_code}"
        )

    return BeautifulSoup(response.text, "html.parser")


def extract_facility_links(soup, page_url):

    facilities = {}

    for anchor in soup.find_all("a", href=True):

        full_url = urljoin(page_url, anchor["href"])
        parsed = urlparse(full_url)

        if parsed.scheme != "https":
            continue

        if parsed.netloc != WEBSITE_HOST:
            continue

        path = parsed.path.rstrip("/")

        if re.fullmatch(r"/communities/[^/]+", path):

            clean_url = f"{BASE_URL}{path}"

            facilities[clean_url] = anchor.get_text(
                " ", strip=True
            )

    return facilities
def scrape_facility(discovery_record):

    facility_url = discovery_record["facility_url"]

    soup = fetch_website_page(facility_url)

    # Extract the official facility name
    heading = soup.select_one("div.wrap h1")

    if heading is None:
        raise ValueError("Facility name heading not found.")

    name = heading.get_text(" ", strip=True)

    # Locate the facility description list
    detail_list = soup.select_one("dl.detail")

    if detail_list is None:
        raise ValueError("Facility detail section not found.")

    # Map description labels to their corresponding values
    fields = {}

    for term in detail_list.find_all("dt", recursive=False):

        label = term.get_text(" ", strip=True).casefold()

        description = term.find_next_sibling()

        if description is None or description.name != "dd":
            raise ValueError(
                f"No description found for field: {label}"
            )

        if label in fields:
            raise ValueError(
                f"Duplicate field label: {label}"
            )

        fields[label] = description

    # Validate required website fields
    required_labels = {
        "address",
        "care offerings"
    }

    missing_labels = required_labels - set(fields)

    if missing_labels:
        raise ValueError(
            f"Missing website fields: {missing_labels}"
        )

    # --------------------------------------------------------
    # Extract and separate the address
    # --------------------------------------------------------

    address_lines = [
        line.strip()
        for line in fields["address"].get_text(
            "\n", strip=True
        ).splitlines()
        if line.strip()
    ]

    if len(address_lines) != 2:
        raise ValueError(
            f"Unexpected address format: {address_lines}"
        )

    street = address_lines[0]

    city_state_zip = address_lines[1]

    address_match = re.fullmatch(
        r"(.+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)",
        city_state_zip
    )

    if address_match is None:
        raise ValueError(
            f"Could not parse city/state/ZIP: {city_state_zip}"
        )

    city = address_match.group(1).strip()
    state = address_match.group(2)
    zip_code = address_match.group(3)

    # --------------------------------------------------------
    # Extract every individual care offering
    # --------------------------------------------------------

    care_offerings = [
        badge.get_text(" ", strip=True)
        for badge in fields["care offerings"].select(
            "span.badge"
        )
        if badge.get_text(" ", strip=True)
    ]

    # Remove repeated offerings while preserving order
    care_offerings = list(dict.fromkeys(care_offerings))

    if not care_offerings:
        raise ValueError("No care offerings extracted.")

    # --------------------------------------------------------
    # Extract supplementary contact information
    # --------------------------------------------------------

    administrator = (
        fields["administrator"].get_text(" ", strip=True)
        if "administrator" in fields
        else ""
    )

    phone = (
        fields["phone"].get_text(" ", strip=True)
        if "phone" in fields
        else ""
    )

    # --------------------------------------------------------
    # Validate mandatory extracted values
    # --------------------------------------------------------

    mandatory_values = {
        "name": name,
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "care_offerings": care_offerings
    }

    missing_values = [
        field
        for field, value in mandatory_values.items()
        if not value
    ]

    if missing_values:
        raise ValueError(
            f"Missing required values: {missing_values}"
        )

    # Return a structured facility record
    return {
        "facility_slug": discovery_record["facility_slug"],
        "name": name,
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "care_offerings": care_offerings,
        "administrator": administrator,
        "phone": phone,
        "raw_address": ", ".join(address_lines),
        "facility_url": facility_url,
        "discovery_source": discovery_record["discovery_source"],
        "homepage_only": discovery_record["homepage_only"],
        "scraped_at": datetime.now(timezone.utc).isoformat()
    }
STREET_ALIASES = {
    "street": "st",
    "road": "rd",
    "avenue": "ave",
    "drive": "dr",
    "lane": "ln",
    "boulevard": "blvd",
    "pike": "pk",
    "court": "ct",
    "circle": "cir",
    "highway": "hwy",
    "parkway": "pkwy",
    "place": "pl",
    "terrace": "ter",
    "trail": "trl",
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
    "northwest": "nw",
    "northeast": "ne",
    "southwest": "sw",
    "southeast": "se"
}

CARE_TYPE_MAP = {
    "Assisted Living": "Assisted Living",
    "Memory Support": "Memory Care",
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing"
}


def clean_text(value):

    if value is None or pd.isna(value):
        return ""

    value = unicodedata.normalize(
        "NFKC", str(value)
    ).casefold().strip()

    return re.sub(r"\s+", " ", value)


def normalize_name(value):

    value = clean_text(value)

    value = value.replace("&", " and ")

    value = re.sub(r"[^\w\s]", " ", value)

    return re.sub(r"\s+", " ", value).strip()


def normalize_street(value):

    value = clean_text(value)

    value = re.sub(r"[.,]", "", value)
    value = re.sub(r"[^a-z0-9\s-]", " ", value)

    tokens = value.split()

    tokens = [
        STREET_ALIASES.get(token, token)
        for token in tokens
    ]

    return " ".join(tokens)


def normalize_city(value):

    return normalize_name(value)


def normalize_state(value):

    return clean_text(value).upper()


def normalize_zip(value):

    value = clean_text(value)

    match = re.fullmatch(
        r"(\d{5})(?:-\d{4})?", value
    )

    return match.group(1) if match else ""


def normalize_phone(value):

    digits = re.sub(r"\D", "", clean_text(value))

    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]

    return digits if len(digits) == 10 else ""


def is_po_box(value):

    normalized = normalize_street(value)

    return bool(
        re.match(
            r"^(?:po|p o|post office)\s+box\b",
            normalized
        )
    )


def nonempty_equal(left, right):

    return bool(left and right and left == right)


def physical_address_key(street, city, state, zip_code):

    components = [
        normalize_street(street),
        normalize_city(city),
        normalize_state(state),
        normalize_zip(zip_code)
    ]

    if not all(components) or is_po_box(street):
        return ""

    return "|".join(components)
def fetch_all_crm_contacts(page_size=50):

    all_contacts = []
    expected_total = None
    page = 1

    while True:

        response = crm_session.get(
            f"{API_BASE}/contacts",
            params={
                "page": page,
                "page_size": page_size
            },
            timeout=30,
            allow_redirects=False
        )

        if response.status_code != 200:
            raise RuntimeError(
                f"Contact extraction failed: HTTP "
                f"{response.status_code}"
            )

        payload = response.json()

        if not isinstance(payload, dict):
            raise ValueError("Unexpected contact response structure.")

        required_keys = {
            "data", "page", "page_size", "total"
        }

        if not required_keys.issubset(payload):
            raise ValueError("Missing contact pagination fields.")

        records = payload["data"]

        if not isinstance(records, list):
            raise ValueError("Unexpected contact data structure.")

        if payload["page"] != page:
            raise ValueError("Incorrect contact page returned.")

        if payload["page_size"] != page_size:
            raise ValueError("Unexpected contact page size.")

        if expected_total is None:
            expected_total = payload["total"]

        elif payload["total"] != expected_total:
            raise ValueError(
                "Contact inventory changed during extraction."
            )

        expected_page_count = max(
            0,
            min(
                page_size,
                expected_total - (page - 1) * page_size
            )
        )

        if len(records) != expected_page_count:
            raise ValueError("Contact page count mismatch.")

        all_contacts.extend(records)

        print(
            f"Contact Page {page}: "
            f"{len(records)} records | "
            f"Cumulative: {len(all_contacts)}"
        )

        if len(all_contacts) >= expected_total:
            break

        page += 1

    if len(all_contacts) != expected_total:
        raise ValueError("Contact count reconciliation failed.")

    return all_contacts


def get_contact_name(contact):

    for field in ["full_name", "name", "contact_name"]:

        value = contact.get(field)

        if value is not None and not pd.isna(value):

            if str(value).strip():
                return str(value).strip()

    parts = []

    for field in ["first_name", "last_name"]:

        value = contact.get(field)

        if value is not None and not pd.isna(value):

            if str(value).strip():
                parts.append(str(value).strip())

    return " ".join(parts)
def stable_hash(value):

    canonical = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        default=str
    )

    return hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()


def financial_values(account):

    revenue = pd.to_numeric(
        account["lifetime_revenue"],
        errors="coerce"
    )

    ar = pd.to_numeric(
        account["outstanding_ar"],
        errors="coerce"
    )

    if pd.isna(revenue) or pd.isna(ar):
        raise ValueError("Unknown financial balance.")

    if revenue < 0 or ar < 0:
        raise ValueError("Negative financial balance requires review.")

    return float(revenue), float(ar)


def requires_chow(account):

    revenue, ar = financial_values(account)

    return revenue > 0 and ar > 0


def append_note(existing_note, addition):

    existing = str(existing_note or "").strip()

    if addition in existing:
        return existing

    return (
        f"{existing}\n{addition}"
        if existing
        else addition
    )


def patch_operation(account, changes):

    effective_changes = {
        field: value
        for field, value in changes.items()
        if account.get(field) != value
    }

    return {
        "method": "PATCH",
        "account_id": account["account_id"],
        "payload": effective_changes,
        "before": {
            field: account.get(field)
            for field in effective_changes
        },
        "expected_account": {key: account[key] for key in REQUIRED_FIELDS}
    }


def create_operation(facility, note):

    return {
        "method": "POST",
        "account_id": None,
        "payload": {
            "name": facility["name"],
            "parent_id": BELLHAVEN_PARENT_ID,
            "billing_street": facility["street"],
            "billing_city": facility["city"],
            "billing_state": facility["state"],
            "billing_zip": facility["zip"],
            "care_type": facility["care_types_norm"][0],
            "status": "Active",
            "phone": facility["phone"],
            "note": note
        },
        "before": {},
        "expected_account": None
    }


def candidate_evidence(group):

    columns = [
        "account_id",
        "crm_name",
        "parent_name",
        "crm_street",
        "crm_city",
        "crm_state",
        "crm_zip",
        "status",
        "lifetime_revenue",
        "outstanding_ar",
        "evidence_tier",
        "same_name",
        "same_phone",
        "compatible_care",
        "administrator_name_match",
        "crm_contact_count"
    ]

    return group[columns].to_dict(orient="records")


def add_proposal(
    action,
    subject,
    facility_slug,
    reason,
    operations,
    evidence,
    confidence,
    manual_review=False
):

    operations = [
        operation
        for operation in operations
        if operation["method"] == "POST"
        or operation["payload"]
    ]

    proposal = {
        "action": action,
        "subject": subject,
        "facility_slug": facility_slug,
        "reason": reason,
        "confidence": confidence,
        "manual_review": manual_review,
        "operations": operations,
        "evidence": evidence
    }

    # Exclude volatile timestamps from proposal identity.
    identity_operations = []

    for operation in operations:

        identity_operations.append({
            "method": operation["method"],
            "account_id": operation["account_id"],
            "payload": operation["payload"],
            "before": operation["before"]
        })

    proposal["proposal_id"] = stable_hash({
        "action": action,
        "subject": subject,
        "facility_slug": facility_slug,
        "operations": identity_operations,
        "evidence": evidence
    })[:24]

    proposal["decision_status"] = "PENDING"
    proposal["execution_status"] = "NOT_EXECUTED"

    proposals.append(proposal)


def facility_evidence(facility, group):

    return {
        "source_url": facility["facility_url"],
        "website_name": facility["name"],
        "website_address": facility["raw_address"],
        "website_phone": facility["phone"],
        "website_administrator": facility["administrator"],
        "website_care_offerings": facility["care_offerings"],
        "discovery_source": facility["discovery_source"],
        "crm_candidates": candidate_evidence(group)
    }


def remove_resolved_candidates(group):

    retained = []

    group_ids = set(group["account_id"])

    for candidate in group.to_dict(orient="records"):

        account = ACCOUNT_LOOKUP[candidate["account_id"]]

        duplicate_target = account.get("duplicate_of_account")
        chow_target = account.get("chow_current_account")

        if duplicate_target and duplicate_target in group_ids:

            target = ACCOUNT_LOOKUP.get(duplicate_target)

            if (
                target
                and account["status"] == "Inactive"
                and target["status"] == "Active"
            ):
                continue

        if chow_target and chow_target in group_ids:

            target = ACCOUNT_LOOKUP.get(chow_target)

            if (
                target
                and target["parent_id"] == BELLHAVEN_PARENT_ID
                and target["status"] == "Active"
            ):
                continue

        retained.append(candidate["account_id"])

    return group[
        group["account_id"].isin(retained)
    ].copy()


def standard_corrections(facility, account):

    changes = {}

    if account["name"] != facility["name"]:
        changes["name"] = facility["name"]

    if account["parent_id"] != BELLHAVEN_PARENT_ID:
        changes["parent_id"] = BELLHAVEN_PARENT_ID

    if (
        normalize_phone(account["phone"])
        != normalize_phone(facility["phone"])
    ):
        changes["phone"] = facility["phone"]

    if (
        normalize_zip(account["billing_zip"])
        != normalize_zip(facility["zip"])
    ):
        changes["billing_zip"] = facility["zip"]

    # Keep equivalent address abbreviations unchanged.
    # PO Box replacement is handled separately.

    return changes


def handle_single_match(facility, candidate, group):

    account = ACCOUNT_LOOKUP[candidate["account_id"]]

    evidence = facility_evidence(facility, group)

    resolved_account_ids.add(account["account_id"])

    if (
        account.get("chow_current_account")
        or account.get("duplicate_of_account")
    ):

        add_proposal(
            "REVIEW_EXISTING_RELATIONSHIP",
            facility["name"],
            facility["facility_slug"],
            "Existing account relationship requires validation.",
            [],
            evidence,
            "REVIEW_REQUIRED",
            True
        )

        return

    if account["status"] != "Active":

        add_proposal(
            "REVIEW_INACTIVE_ACCOUNT",
            facility["name"],
            facility["facility_slug"],
            "Website facility matched a non-active CRM account.",
            [],
            evidence,
            "REVIEW_REQUIRED",
            True
        )

        return

    if not candidate["compatible_care"]:

        add_proposal(
            "REVIEW_CARE_CONFLICT",
            facility["name"],
            facility["facility_slug"],
            "Facility identity or care classification requires review.",
            [],
            evidence,
            "REVIEW_REQUIRED",
            True
        )

        return

    moving_parent = (
        account["parent_id"] != BELLHAVEN_PARENT_ID
    )

    if (
        moving_parent
        and account["parent_id"]
        and account["parent_id"] not in ACQUISITION_PARENTS
    ):

        add_proposal(
            "REVIEW_OWNERSHIP",
            facility["name"],
            facility["facility_slug"],
            "Existing parent is outside the documented acquisition groups.",
            [],
            evidence,
            "REVIEW_REQUIRED",
            True
        )

        return

    # CHOW financial protection.
    if moving_parent and requires_chow(account):

        evidence["acquisition_source"] = acquisition_evidence[
            "source_url"
        ]

        evidence["acquisition_text"] = acquisition_evidence[
            "source_text"
        ]

        evidence["protected_financial_history"] = {
            "lifetime_revenue": account["lifetime_revenue"],
            "outstanding_ar": account["outstanding_ar"]
        }

        successor_note = (
            f"Current Bellhaven facility following ownership change. "
            f"Historical account: {account['account_id']}. "
            f"Website source: {facility['facility_url']}. "
            f"Care offerings: "
            f"{', '.join(facility['care_offerings'])}."
        )

        create_successor = create_operation(
            facility,
            successor_note
        )

        link_historical = patch_operation(
            account,
            {
                "chow_current_account": "$created_account_id"
            }
        )

        add_proposal(
            "CHOW",
            facility["name"],
            facility["facility_slug"],
            "Parent correction with both lifetime revenue and "
            "outstanding AR. Create a successor and change only "
            "the historical account's CHOW pointer.",
            [create_successor, link_historical],
            evidence,
            "HIGH"
        )

        return

    changes = standard_corrections(facility, account)

    # Ashtabula-style PO Box case.
    if (
        candidate["is_po_box"]
        and candidate["same_name"]
        and candidate["same_phone"]
        and candidate["same_city"]
        and candidate["same_state"]
        and candidate["same_zip"]
    ):

        changes["billing_street"] = facility["street"]

        add_proposal(
            "ADDRESS_CORRECTION_REVIEW",
            facility["name"],
            facility["facility_slug"],
            "Name, phone, city, state, ZIP and care agree. "
            "Website provides a physical street address while "
            "the CRM uses a PO Box. Confirm that replacing the "
            "billing address is appropriate.",
            [patch_operation(account, changes)],
            evidence,
            "HIGH_IDENTITY_MATCH",
            True
        )

        return

    if not changes:

        no_action_records.append({
            "facility": facility["name"],
            "account_id": account["account_id"],
            "reason": "Existing account matches required fields."
        })

        return

    if moving_parent:

        action = "REPARENT_DIRECT"

        evidence["acquisition_source"] = acquisition_evidence[
            "source_url"
        ]

        evidence["acquisition_text"] = acquisition_evidence[
            "source_text"
        ]

        reason = (
            "Verified facility identity with an incorrect or "
            "missing parent. CHOW financial condition is not met."
        )

    elif "name" in changes:

        action = "RENAME_UPDATE"

        reason = (
            "Physical location and care match the website; "
            "CRM facility name differs from current branding."
        )

    elif "billing_zip" in changes:

        action = "ADDRESS_CORRECTION"

        reason = (
            "Street, city and state match with corroborating "
            "identity evidence. CRM ZIP differs from the website."
        )

    else:

        action = "UPDATE_FIELDS"

        reason = "Verified website information differs from CRM."

    add_proposal(
        action,
        facility["name"],
        facility["facility_slug"],
        reason,
        [patch_operation(account, changes)],
        evidence,
        "HIGH"
    )


def handle_duplicate_group(facility, group):

    evidence = facility_evidence(facility, group)

    records = group.to_dict(orient="records")

    for candidate in records:
        resolved_account_ids.add(candidate["account_id"])

    # Protect existing links, inactive records and financial history.
    for candidate in records:

        account = ACCOUNT_LOOKUP[candidate["account_id"]]

        revenue, ar = financial_values(account)

        if (
            revenue > 0
            or ar > 0
            or account["status"] != "Active"
            or account.get("chow_current_account")
            or account.get("duplicate_of_account")
            or not candidate["compatible_care"]
        ):

            add_proposal(
                "REVIEW_COMPLEX_DUPLICATES",
                facility["name"],
                facility["facility_slug"],
                "Duplicate group contains financial history, "
                "existing links, non-active records or care conflicts.",
                [],
                evidence,
                "REVIEW_REQUIRED",
                True
            )

            return

    # Select survivors using current ownership, name,
    # phone and administrator evidence.
    def survivor_rank(candidate):

        return (
            candidate["parent_id"] == BELLHAVEN_PARENT_ID,
            bool(candidate["same_name"]),
            bool(candidate["same_phone"]),
            bool(candidate["administrator_name_match"]),
            candidate["crm_contact_count"]
        )

    ranked = sorted(
        records,
        key=survivor_rank,
        reverse=True
    )

    best_rank = survivor_rank(ranked[0])

    tied = [
        candidate
        for candidate in ranked
        if survivor_rank(candidate) == best_rank
    ]

    manual_review = len(tied) > 1

    if manual_review:

        # Neutral suggested survivor when no existing record
        # has stronger identity or financial evidence.
        unassigned = [
            candidate
            for candidate in tied
            if not candidate["parent_id"]
        ]

        survivor = (
            unassigned[0]
            if len(unassigned) == 1
            else sorted(
                tied,
                key=lambda x: x["account_id"]
            )[0]
        )

        reason = (
            "Multiple accounts share the same physical location "
            "and care type, with no decisive survivor evidence. "
            "Suggested survivor is a reviewer decision, not a "
            "verified identity preference."
        )

        evidence["alternative_survivor_ids"] = [
            candidate["account_id"]
            for candidate in tied
        ]

    else:

        survivor = ranked[0]

        reason = (
            "Shared physical address and compatible care, with "
            "a preferred survivor supported by current ownership, "
            "name, phone or administrator evidence."
        )

    survivor_account = ACCOUNT_LOOKUP[
        survivor["account_id"]
    ]

    evidence["suggested_survivor"] = {
        "account_id": survivor_account["account_id"],
        "name": survivor_account["name"],
        "parent_name": survivor_account["parent_name"]
    }

    operations = []

    survivor_changes = standard_corrections(
        facility,
        survivor_account
    )

    if survivor_changes:

        operations.append(
            patch_operation(
                survivor_account,
                survivor_changes
            )
        )

    for candidate in records:

        if candidate["account_id"] == survivor["account_id"]:
            continue

        duplicate = ACCOUNT_LOOKUP[
            candidate["account_id"]
        ]

        duplicate_note = (
            f"Duplicate of {facility['name']} "
            f"({survivor['account_id']}). "
            f"Same normalized facility address and compatible "
            f"care offering. Website source: "
            f"{facility['facility_url']}. "
            f"Existing account retained for audit history."
        )

        operations.append(
            patch_operation(
                duplicate,
                {
                    "status": "Inactive",
                    "duplicate_of_account": survivor["account_id"],
                    "note": append_note(
                        duplicate["note"],
                        duplicate_note
                    )
                }
            )
        )

    add_proposal(
        (
            "DUPLICATE_RESOLUTION_REVIEW"
            if manual_review
            else "DUPLICATE_RESOLUTION"
        ),
        facility["name"],
        facility["facility_slug"],
        reason,
        operations,
        evidence,
        (
            "REVIEW_REQUIRED"
            if manual_review
            else "HIGH"
        ),
        manual_review
    )
def utc_now():

    return datetime.now(timezone.utc).isoformat()


def serialize_json(value):

    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        default=str
    )


@contextmanager
def ledger_connection(db_path=DB_PATH):

    connection = sqlite3.connect(
        str(db_path),
        timeout=30
    )

    connection.row_factory = sqlite3.Row

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")

    try:

        yield connection
        connection.commit()

    except Exception:

        connection.rollback()
        raise

    finally:

        connection.close()


def initialize_ledger(db_path=DB_PATH):

    with ledger_connection(db_path) as connection:

        connection.executescript("""
        CREATE TABLE IF NOT EXISTS proposals (

            proposal_id TEXT PRIMARY KEY,

            action TEXT NOT NULL,

            subject TEXT NOT NULL,

            facility_slug TEXT,

            confidence TEXT NOT NULL,

            manual_review INTEGER NOT NULL,

            proposal_json TEXT NOT NULL,

            decision_status TEXT NOT NULL
                DEFAULT 'PENDING'
                CHECK (
                    decision_status IN (
                        'PENDING',
                        'APPROVED',
                        'REJECTED'
                    )
                ),

            execution_status TEXT NOT NULL
                DEFAULT 'NOT_EXECUTED'
                CHECK (
                    execution_status IN (
                        'NOT_EXECUTED',
                        'IN_PROGRESS',
                        'SUCCEEDED',
                        'FAILED',
                        'PARTIAL',
                        'UNCERTAIN',
                        'NO_WRITE'
                    )
                ),

            decision_reason TEXT,

            reviewed_by TEXT,

            reviewed_at TEXT,

            execution_error TEXT,

            created_account_id TEXT,

            is_current INTEGER NOT NULL DEFAULT 1,

            first_seen_at TEXT NOT NULL,

            last_seen_at TEXT NOT NULL,

            executed_at TEXT

        );

        CREATE TABLE IF NOT EXISTS operation_log (

            proposal_id TEXT NOT NULL,

            operation_index INTEGER NOT NULL,

            method TEXT NOT NULL,

            target_account_id TEXT,

            planned_payload_json TEXT NOT NULL,

            resolved_payload_json TEXT,

            operation_status TEXT NOT NULL
                DEFAULT 'READY'
                CHECK (
                    operation_status IN (
                        'READY',
                        'STARTED',
                        'VERIFIED',
                        'FAILED',
                        'UNCERTAIN'
                    )
                ),

            response_status INTEGER,

            response_json TEXT,

            result_account_id TEXT,

            error_message TEXT,

            started_at TEXT,

            completed_at TEXT,

            PRIMARY KEY (
                proposal_id,
                operation_index
            ),

            FOREIGN KEY (proposal_id)
                REFERENCES proposals(proposal_id)

        );

        CREATE TABLE IF NOT EXISTS audit_events (

            event_id INTEGER PRIMARY KEY AUTOINCREMENT,

            proposal_id TEXT,

            event_type TEXT NOT NULL,

            actor TEXT NOT NULL,

            event_details TEXT,

            event_at TEXT NOT NULL,

            FOREIGN KEY (proposal_id)
                REFERENCES proposals(proposal_id)

        );

        CREATE INDEX IF NOT EXISTS idx_proposal_decision

        ON proposals (
            decision_status,
            execution_status,
            is_current
        );

        CREATE INDEX IF NOT EXISTS idx_audit_proposal

        ON audit_events (
            proposal_id,
            event_at
        );

        """)


def log_audit_event(
    connection,
    proposal_id,
    event_type,
    actor,
    details=None
):

    connection.execute(
        """
        INSERT INTO audit_events (
            proposal_id,
            event_type,
            actor,
            event_details,
            event_at
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            proposal_id,
            event_type,
            actor,
            serialize_json(details or {}),
            utc_now()
        )
    )


def register_proposals(
    incoming_proposals,
    db_path=DB_PATH
):

    inserted = 0
    existing = 0

    incoming_ids = [
        proposal["proposal_id"]
        for proposal in incoming_proposals
    ]

    if len(incoming_ids) != len(set(incoming_ids)):

        raise ValueError(
            "Incoming proposal identifiers are not unique."
        )

    timestamp = utc_now()

    with ledger_connection(db_path) as connection:

        connection.execute("BEGIN IMMEDIATE")
        blocked = connection.execute("SELECT COUNT(*) FROM proposals WHERE execution_status IN ('IN_PROGRESS','PARTIAL','UNCERTAIN','FAILED') OR (decision_status='APPROVED' AND execution_status='NOT_EXECUTED')").fetchone()[0]
        if blocked:
            raise RuntimeError("Resolve outstanding approved or uncertain executions before syncing.")

        # Mark proposals absent from the latest successful
        # reconciliation as no longer current.
        # Historical decisions and execution logs are retained.

        connection.execute(
            "UPDATE proposals SET is_current = 0"
        )

        for proposal in incoming_proposals:

            proposal_id = proposal["proposal_id"]

            previous = connection.execute(
                """
                SELECT *
                FROM proposals
                WHERE proposal_id = ?
                """,
                (proposal_id,)
            ).fetchone()

            if previous is not None:

                existing += 1

                connection.execute(
                    """
                    UPDATE proposals
                    SET
                        is_current = 1,
                        last_seen_at = ?
                    WHERE proposal_id = ?
                    """,
                    (
                        timestamp,
                        proposal_id
                    )
                )

                # Refresh evidence for undecided proposals only.
                # Approved and rejected snapshots remain immutable.

                if (
                    previous["decision_status"] == "PENDING"
                    and previous["execution_status"]
                    == "NOT_EXECUTED"
                ):

                    connection.execute(
                        """
                        UPDATE proposals
                        SET proposal_json = ?
                        WHERE proposal_id = ?
                        """,
                        (
                            serialize_json(proposal),
                            proposal_id
                        )
                    )

                continue

            connection.execute(
                """
                INSERT INTO proposals (

                    proposal_id,
                    action,
                    subject,
                    facility_slug,
                    confidence,
                    manual_review,
                    proposal_json,
                    first_seen_at,
                    last_seen_at

                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal_id,
                    proposal["action"],
                    proposal["subject"],
                    proposal["facility_slug"],
                    proposal["confidence"],
                    int(proposal["manual_review"]),
                    serialize_json(proposal),
                    timestamp,
                    timestamp
                )
            )

            inserted += 1

            for index, operation in enumerate(
                proposal["operations"]
            ):

                connection.execute(
                    """
                    INSERT INTO operation_log (

                        proposal_id,
                        operation_index,
                        method,
                        target_account_id,
                        planned_payload_json

                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        proposal_id,
                        index,
                        operation["method"],
                        operation["account_id"],
                        serialize_json(
                            operation["payload"]
                        )
                    )
                )

            log_audit_event(
                connection,
                proposal_id,
                "PROPOSAL_REGISTERED",
                "SYSTEM",
                {
                    "action": proposal["action"],
                    "subject": proposal["subject"]
                }
            )

        log_audit_event(
            connection,
            None,
            "QUEUE_SYNCHRONIZED",
            "SYSTEM",
            {
                "incoming": len(incoming_proposals),
                "inserted": inserted,
                "existing": existing
            }
        )

    return {
        "incoming": len(incoming_proposals),
        "inserted": inserted,
        "existing": existing
    }


def record_decision(
    proposal_id,
    decision,
    reviewer,
    reason,
    db_path=DB_PATH
):

    decision = decision.strip().upper()

    reviewer = reviewer.strip()

    reason = reason.strip()

    if decision not in {"APPROVED", "REJECTED"}:

        raise ValueError("Invalid decision.")

    if not reviewer:

        raise ValueError("Reviewer identity is required.")

    if not reason:

        raise ValueError("Decision reason is required.")

    with ledger_connection(db_path) as connection:

        connection.execute("BEGIN IMMEDIATE")

        proposal = connection.execute(
            """
            SELECT *
            FROM proposals
            WHERE proposal_id = ?
            """,
            (proposal_id,)
        ).fetchone()

        if proposal is None:

            raise ValueError("Proposal does not exist.")

        if proposal["decision_status"] != "PENDING":

            raise ValueError(
                "Proposal has already been decided."
            )

        if not proposal["is_current"]:

            raise ValueError(
                "Proposal is no longer current."
            )

        if (
            proposal["execution_status"]
            != "NOT_EXECUTED"
        ):

            raise ValueError(
                "Proposal already has execution activity."
            )

        connection.execute(
            """
            UPDATE proposals
            SET
                decision_status = ?,
                decision_reason = ?,
                reviewed_by = ?,
                reviewed_at = ?
            WHERE proposal_id = ?
            """,
            (
                decision,
                reason,
                reviewer,
                utc_now(),
                proposal_id
            )
        )

        log_audit_event(
            connection,
            proposal_id,
            f"PROPOSAL_{decision}",
            reviewer,
            {"reason": reason}
        )

    # This function records decisions only.
    # It does not execute CRM API requests.

    return decision


def get_review_queue(db_path=DB_PATH):

    with ledger_connection(db_path) as connection:

        return pd.read_sql_query(
            """
            SELECT
                proposal_id,
                action,
                subject,
                confidence,
                manual_review,
                decision_status,
                execution_status,
                is_current,
                reviewed_by,
                reviewed_at,
                decision_reason
            FROM proposals
            ORDER BY
                CASE decision_status
                    WHEN 'PENDING' THEN 1
                    WHEN 'APPROVED' THEN 2
                    WHEN 'REJECTED' THEN 3
                END,
                subject
            """,
            connection
        )


def load_proposal(
    proposal_id,
    db_path=DB_PATH
):

    with ledger_connection(db_path) as connection:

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

        result = dict(row)

        result["proposal"] = json.loads(
            result["proposal_json"]
        )

        return result


def get_operation_log(
    proposal_id,
    db_path=DB_PATH
):

    with ledger_connection(db_path) as connection:

        return pd.read_sql_query(
            """
            SELECT *
            FROM operation_log
            WHERE proposal_id = ?
            ORDER BY operation_index
            """,
            connection,
            params=(proposal_id,)
        )


def get_audit_history(db_path=DB_PATH):

    with ledger_connection(db_path) as connection:

        return pd.read_sql_query(
            """
            SELECT *
            FROM audit_events
            ORDER BY event_id
            """,
            connection
        )
def build_snapshot(token=None, *, accounts=None, facilities=None, contacts=None, about_text=None):
    """Build fresh proposals. Optional supplied records support offline tests only."""
    global crm_session, website_session, crm_df, facility_df, advertised_count
    global BELLHAVEN_PARENT_ID, acquisition_evidence, corporate_parents, acquisition_parent_names
    global ACCOUNT_LOOKUP, FACILITY_LOOKUP, ACQUISITION_PARENTS, proposals, no_action_records, resolved_account_ids
    supplied = [accounts is not None, facilities is not None, contacts is not None, about_text is not None]
    if any(supplied) and not all(supplied):
        raise ValueError("Supply all four offline inputs, or none.")
    if not all(supplied):
        if not token or not token.strip():
            raise ValueError("BELLHAVEN_API_TOKEN is required.")
        with ReadOnlySession() as crm_session, ReadOnlySession() as website_session:
            crm_session.headers.update({"Authorization": "Bearer " + token.strip(), "Accept": "application/json"})
            accounts = fetch_all_crm_accounts()
            contacts = fetch_all_crm_contacts()
            homepage_soup = fetch_website_page(BASE_URL)
            homepage_text = homepage_soup.get_text(' ', strip=True)
            count_matches = set((int(value) for value in re.findall('\\b(\\d+)\\s+communities\\b', homepage_text, flags=re.IGNORECASE)))
            advertised_count = next(iter(count_matches)) if len(count_matches) == 1 else None
            homepage_facilities = extract_facility_links(homepage_soup, BASE_URL)
            pass
            pass
            for url, name in sorted(homepage_facilities.items()):
                pass
            pass
            pass
            pending_pages = deque([DIRECTORY_URL])
            visited_pages = set()
            directory_facilities = {}
            directory_page_results = []
            while pending_pages:
                page_url = pending_pages.popleft()
                if page_url in visited_pages:
                    continue
                if len(visited_pages) >= 100:
                    raise RuntimeError('Directory crawl safety limit reached.')
                soup = fetch_website_page(page_url)
                visited_pages.add(page_url)
                page_facilities = extract_facility_links(soup, page_url)
                directory_facilities.update(page_facilities)
                directory_page_results.append({'page_url': page_url, 'facility_count': len(page_facilities)})
                pass
                pass
                for anchor in soup.find_all('a', href=True):
                    full_url = urljoin(page_url, anchor['href'])
                    parsed = urlparse(full_url)
                    if parsed.scheme == 'https' and parsed.netloc == WEBSITE_HOST and (parsed.path.rstrip('/') == '/communities') and re.fullmatch('page=\\d+', parsed.query):
                        page_number = int(parsed.query.split('=')[1])
                        next_url = DIRECTORY_URL if page_number == 1 else f'{DIRECTORY_URL}?page={page_number}'
                        if next_url not in visited_pages and next_url not in pending_pages:
                            pending_pages.append(next_url)
            pass
            pass
            directory_urls = set(directory_facilities)
            homepage_urls = set(homepage_facilities)
            homepage_only_urls = homepage_urls - directory_urls
            all_facility_urls = sorted(directory_urls | homepage_urls)
            facility_discovery_records = []
            for url in all_facility_urls:
                sources = []
                if url in directory_urls:
                    sources.append('Directory')
                if url in homepage_urls:
                    sources.append('Homepage')
                facility_discovery_records.append({'facility_slug': url.rstrip('/').split('/')[-1], 'facility_url': url, 'discovery_source': ' + '.join(sources), 'homepage_only': url in homepage_only_urls})
            facility_links_df = pd.DataFrame(facility_discovery_records)
            pass
            pass
            pass
            pass
            pass
            for url in sorted(homepage_only_urls):
                pass
            pass
            pass
            if advertised_count is None:
                raise ValueError('Could not determine an unambiguous homepage count. Manual verification required.')
            if len(all_facility_urls) != advertised_count:
                raise ValueError(f'Roster mismatch: homepage advertises {advertised_count} communities, but {len(all_facility_urls)} unique links were discovered.')
            if facility_links_df['facility_url'].duplicated().any():
                raise ValueError('Duplicate facility URLs detected.')
            facility_records = []
            scraping_errors = []
            discovery_records = facility_links_df.to_dict(orient='records')
            expected_facilities = len(discovery_records)
            for position, discovery_record in enumerate(discovery_records, start=1):
                try:
                    facility = scrape_facility(discovery_record)
                    facility_records.append(facility)
                    pass
                except Exception as error:
                    scraping_errors.append({'facility_slug': discovery_record['facility_slug'], 'facility_url': discovery_record['facility_url'], 'error': str(error)})
                    pass
            pass
            pass
            pass
            pass
            pass
            pass
            if scraping_errors:
                pass
                pass
                raise RuntimeError('Incomplete facility extraction. Downstream reconciliation must not proceed.')
            if len(facility_records) != expected_facilities:
                raise ValueError('Facility count validation failed.')
            if len(facility_records) != advertised_count:
                raise ValueError('Homepage roster reconciliation failed.')
            validated_facilities = pd.DataFrame(facility_records)
            if validated_facilities['facility_url'].duplicated().any():
                raise ValueError('Duplicate facility URLs detected.')
            if validated_facilities['facility_slug'].duplicated().any():
                raise ValueError('Duplicate facility slugs detected.')
            valid_zip = validated_facilities['zip'].str.fullmatch('\\d{5}(?:-\\d{4})?')
            if not valid_zip.all():
                raise ValueError('Invalid ZIP code detected.')
            facility_df = validated_facilities.copy()
            about_soup = fetch_website_page(ABOUT_URL)
            about_content = about_soup.select_one("div.wrap") or about_soup.find("main")
            if about_content is None:
                raise ValueError("Missing acquisition evidence.")
            about_text = about_content.get_text("\n", strip=True)
    else:
        facility_df = pd.DataFrame(facilities)
        advertised_count = len(facility_df)
    if not accounts or facility_df.empty:
        raise ValueError("Empty CRM or website inventory; refusing to reconcile.")
    if any(not REQUIRED_FIELDS <= set(a) for a in accounts):
        raise ValueError("Incomplete CRM account schema.")
    if any(not CONTACT_FIELDS <= set(c) for c in contacts):
        raise ValueError("Incomplete contact schema.")
    crm_df = pd.DataFrame(accounts).sort_values("account_id").reset_index(drop=True)
    if crm_df["account_id"].duplicated().any():
        raise ValueError("Duplicate account IDs.")
    for a in accounts:
        financial_values(a)
    facility_df = facility_df.sort_values("facility_slug").reset_index(drop=True)
    if facility_df["facility_slug"].duplicated().any() or len(facility_df) != advertised_count:
        raise ValueError("Incomplete or duplicate website roster.")
    if facility_df["phone"].map(normalize_phone).eq("").any():
        raise ValueError("Missing website phone; refusing to overwrite CRM contact details.")
    parents = crm_df[crm_df["name"].str.strip().str.casefold() == "bellhaven senior living (parent account)"]
    if len(parents) != 1 or parents.iloc[0]["status"] != "Active":
        raise ValueError("Bellhaven parent missing, ambiguous or inactive.")
    BELLHAVEN_PARENT_ID = parents.iloc[0]["account_id"]
    corporate_parents = crm_df[crm_df["name"].str.contains(r"\(Parent Account\)", case=False, na=False, regex=True)].copy()
    acquisition_parent_names = ["Harborview Care Group (Parent Account)", "Cedar Trail Communities (Parent Account)"]
    if not all(term in about_text.casefold() for term in ("harborview", "cedar trail")):
        raise ValueError("Acquisition evidence changed; manual inspection required.")
    acquisition_evidence = {"source_url": ABOUT_URL, "source_text": about_text, "retrieved_at": datetime.now(timezone.utc).isoformat()}
    contacts_df = pd.DataFrame(contacts, columns=sorted(CONTACT_FIELDS)).sort_values("contact_id").reset_index(drop=True)
    if contacts_df["contact_id"].duplicated().any() or not contacts_df["account_id"].isin(crm_df["account_id"]).all():
        raise ValueError("Contact integrity failed.")
    facility_norm = facility_df.copy()
    facility_norm['name_norm'] = facility_norm['name'].apply(normalize_name)
    facility_norm['street_norm'] = facility_norm['street'].apply(normalize_street)
    facility_norm['city_norm'] = facility_norm['city'].apply(normalize_city)
    facility_norm['state_norm'] = facility_norm['state'].apply(normalize_state)
    facility_norm['zip_norm'] = facility_norm['zip'].apply(normalize_zip)
    facility_norm['phone_norm'] = facility_norm['phone'].apply(normalize_phone)
    facility_norm['care_types_norm'] = facility_norm['care_offerings'].apply(lambda offerings: [CARE_TYPE_MAP.get(care, care) for care in offerings])
    facility_norm['address_key'] = facility_norm.apply(lambda row: physical_address_key(row['street'], row['city'], row['state'], row['zip']), axis=1)
    unmapped_care = sorted({care for offerings in facility_norm['care_offerings'] for care in offerings if care not in CARE_TYPE_MAP})
    if unmapped_care:
        raise ValueError(f'Unmapped website care offerings: {unmapped_care}')
    if facility_norm['address_key'].eq('').any():
        raise ValueError('Invalid website physical address.')
    pass
    pass
    pass
    pass
    crm_norm = crm_df.copy()
    crm_norm['name_norm'] = crm_norm['name'].apply(normalize_name)
    crm_norm['street_norm'] = crm_norm['billing_street'].apply(normalize_street)
    crm_norm['city_norm'] = crm_norm['billing_city'].apply(normalize_city)
    crm_norm['state_norm'] = crm_norm['billing_state'].apply(normalize_state)
    crm_norm['zip_norm'] = crm_norm['billing_zip'].apply(normalize_zip)
    crm_norm['phone_norm'] = crm_norm['phone'].apply(normalize_phone)
    crm_norm['is_po_box'] = crm_norm['billing_street'].apply(is_po_box)
    crm_norm['address_key'] = crm_norm.apply(lambda row: physical_address_key(row['billing_street'], row['billing_city'], row['billing_state'], row['billing_zip']), axis=1)
    crm_norm['is_corporate_parent'] = crm_norm['name'].str.contains('\\(Parent Account\\)', case=False, na=False, regex=True)
    crm_norm['is_schema_probe'] = (crm_norm['account_id'] == '001E3A965554D33A79') & (crm_norm['name'] == 'Schema Probe — Ignore') & (crm_norm['status'] == 'Inactive') & crm_norm['created_by_candidate'].eq(True)
    crm_matching_pool = crm_norm[~crm_norm['is_corporate_parent'] & ~crm_norm['is_schema_probe']].copy()
    pass
    pass
    pass
    pass
    pass
    pass
    pass
    pass
    candidate_records = []
    for facility in facility_norm.to_dict(orient='records'):
        for account in crm_matching_pool.to_dict(orient='records'):
            same_street = nonempty_equal(facility['street_norm'], account['street_norm'])
            same_city = nonempty_equal(facility['city_norm'], account['city_norm'])
            same_state = nonempty_equal(facility['state_norm'], account['state_norm'])
            same_zip = nonempty_equal(facility['zip_norm'], account['zip_norm'])
            same_phone = nonempty_equal(facility['phone_norm'], account['phone_norm'])
            same_name = nonempty_equal(facility['name_norm'], account['name_norm'])
            name_similarity = round(fuzz.token_sort_ratio(facility['name_norm'], account['name_norm']), 2)
            exact_address = nonempty_equal(facility['address_key'], account['address_key'])
            compatible_care = account['care_type'] in facility['care_types_norm']
            local_match = same_city and same_state
            if exact_address:
                evidence_tier = 'EXACT_ADDRESS'
                evidence_rank = 100
            elif same_street and same_city and same_state and (not account['is_po_box']):
                evidence_tier = 'STREET_CITY_STATE_MATCH'
                evidence_rank = 90
            elif same_street and same_state and same_zip and (not account['is_po_box']):
                evidence_tier = 'STREET_STATE_ZIP_MATCH'
                evidence_rank = 85
            elif local_match and same_name:
                evidence_tier = 'LOCAL_EXACT_NAME'
                evidence_rank = 70
            elif local_match and same_phone:
                evidence_tier = 'LOCAL_PHONE_MATCH'
                evidence_rank = 65
            elif local_match and name_similarity >= 70:
                evidence_tier = 'LOCAL_SIMILAR_NAME'
                evidence_rank = 50
            elif local_match:
                evidence_tier = 'SAME_CITY_STATE_ONLY'
                evidence_rank = 20
            elif same_state and same_name:
                evidence_tier = 'SAME_STATE_NAME_ONLY'
                evidence_rank = 15
            elif same_name:
                evidence_tier = 'NAME_MATCH_GEOGRAPHIC_CONFLICT'
                evidence_rank = 10
            elif same_phone:
                evidence_tier = 'PHONE_MATCH_LOCATION_CONFLICT'
                evidence_rank = 5
            else:
                continue
            candidate_records.append({'facility_slug': facility['facility_slug'], 'website_name': facility['name'], 'website_address': facility['raw_address'], 'website_phone': facility['phone'], 'website_care': facility['care_offerings'], 'facility_url': facility['facility_url'], 'account_id': account['account_id'], 'crm_name': account['name'], 'crm_street': account['billing_street'], 'crm_city': account['billing_city'], 'crm_state': account['billing_state'], 'crm_zip': account['billing_zip'], 'crm_phone': account['phone'], 'crm_care': account['care_type'], 'parent_id': account['parent_id'], 'parent_name': account['parent_name'], 'status': account['status'], 'lifetime_revenue': account['lifetime_revenue'], 'outstanding_ar': account['outstanding_ar'], 'chow_current_account': account['chow_current_account'], 'duplicate_of_account': account['duplicate_of_account'], 'crm_note': account['note'], 'exact_address': exact_address, 'same_street': same_street, 'same_city': same_city, 'same_state': same_state, 'same_zip': same_zip, 'same_phone': same_phone, 'same_name': same_name, 'compatible_care': compatible_care, 'name_similarity': name_similarity, 'is_po_box': account['is_po_box'], 'evidence_tier': evidence_tier, 'evidence_rank': evidence_rank})
    match_candidates_df = pd.DataFrame(candidate_records, columns=['facility_slug', 'website_name', 'website_address', 'website_phone', 'website_care', 'facility_url', 'account_id', 'crm_name', 'crm_street', 'crm_city', 'crm_state', 'crm_zip', 'crm_phone', 'crm_care', 'parent_id', 'parent_name', 'status', 'lifetime_revenue', 'outstanding_ar', 'chow_current_account', 'duplicate_of_account', 'crm_note', 'exact_address', 'same_street', 'same_city', 'same_state', 'same_zip', 'same_phone', 'same_name', 'compatible_care', 'name_similarity', 'is_po_box', 'evidence_tier', 'evidence_rank'])
    for col in ["exact_address", "same_street", "same_city", "same_state", "same_zip", "same_phone", "same_name", "compatible_care", "is_po_box"]:
        match_candidates_df[col] = match_candidates_df[col].astype(bool)
    match_candidates_df = match_candidates_df.sort_values(['facility_slug', 'evidence_rank', 'same_phone', 'name_similarity', 'account_id'], ascending=[True, False, False, False, True]).reset_index(drop=True)
    pass
    pass
    pass
    pass
    address_evidence_tiers = ['EXACT_ADDRESS', 'STREET_CITY_STATE_MATCH', 'STREET_STATE_ZIP_MATCH']
    facility_match_summary = []
    for facility in facility_norm.to_dict(orient='records'):
        candidates = match_candidates_df[match_candidates_df['facility_slug'] == facility['facility_slug']]
        strong_candidates = candidates[candidates['evidence_tier'].isin(address_evidence_tiers)]
        exact_candidates = candidates[candidates['exact_address']]
        local_candidates = candidates[candidates['same_city'] & candidates['same_state']]
        if len(strong_candidates) > 1:
            classification = 'MULTIPLE_ADDRESS_CANDIDATES'
        elif len(exact_candidates) == 1:
            classification = 'UNIQUE_EXACT_ADDRESS'
        elif len(strong_candidates) == 1:
            classification = 'ADDRESS_VARIATION_REVIEW'
        elif not local_candidates.empty:
            classification = 'LOCAL_CANDIDATES_REQUIRE_REVIEW'
        else:
            classification = 'NO_LOCAL_ADDRESS_MATCH'
        facility_match_summary.append({'facility_slug': facility['facility_slug'], 'website_name': facility['name'], 'classification': classification, 'exact_address_candidates': len(exact_candidates), 'strong_address_candidates': len(strong_candidates), 'local_candidates': len(local_candidates), 'total_candidates': len(candidates)})
    facility_match_summary_df = pd.DataFrame(facility_match_summary)
    strong_matches = match_candidates_df[match_candidates_df['evidence_tier'].isin(address_evidence_tiers)]
    cross_facility_collisions = strong_matches.groupby('account_id')['facility_slug'].nunique()
    cross_facility_collisions = cross_facility_collisions[cross_facility_collisions > 1]
    contacts_df['derived_contact_name'] = [get_contact_name(contact) for contact in contacts_df.to_dict(orient='records')]
    contacts_df['contact_name_norm'] = contacts_df['derived_contact_name'].apply(normalize_name)
    pass
    website_admin_lookup = facility_df.set_index('facility_slug')['administrator'].to_dict()
    contact_groups = {account_id: group for account_id, group in contacts_df.groupby('account_id')}
    contact_evidence_records = []
    for candidate in match_candidates_df.to_dict(orient='records'):
        account_id = candidate['account_id']
        website_administrator = website_admin_lookup.get(candidate['facility_slug'], '')
        website_admin_norm = normalize_name(website_administrator)
        account_contacts = contact_groups.get(account_id, contacts_df.iloc[0:0])
        matching_contacts = account_contacts[account_contacts['contact_name_norm'].eq(website_admin_norm) & account_contacts['contact_name_norm'].ne('')]
        contact_evidence_records.append({'facility_slug': candidate['facility_slug'], 'account_id': account_id, 'website_administrator': website_administrator, 'crm_contact_count': len(account_contacts), 'crm_contact_names': account_contacts['derived_contact_name'].tolist(), 'administrator_name_match': not matching_contacts.empty, 'matching_contact_ids': matching_contacts['contact_id'].tolist() if 'contact_id' in matching_contacts.columns else []})
    contact_evidence_df = pd.DataFrame(contact_evidence_records, columns=["facility_slug", "account_id", "website_administrator", "crm_contact_count", "crm_contact_names", "administrator_name_match", "matching_contact_ids"])
    contact_evidence_df["administrator_name_match"] = contact_evidence_df["administrator_name_match"].astype(bool)
    enriched_candidates_df = match_candidates_df.merge(contact_evidence_df, on=['facility_slug', 'account_id'], how='left', validate='one_to_one')
    ACCOUNT_LOOKUP = {row['account_id']: row for row in crm_df.to_dict(orient='records')}
    FACILITY_LOOKUP = {row['facility_slug']: row for row in facility_norm.to_dict(orient='records')}
    ACQUISITION_PARENTS = set(corporate_parents.loc[corporate_parents['name'].isin(acquisition_parent_names), 'account_id'])
    proposals = []
    no_action_records = []
    resolved_account_ids = set()
    for facility in facility_norm.to_dict(orient='records'):
        slug = facility['facility_slug']
        candidates = enriched_candidates_df[enriched_candidates_df['facility_slug'] == slug].copy()
        strong_candidates = candidates[candidates['evidence_tier'].isin(address_evidence_tiers)].copy()
        strong_candidates = remove_resolved_candidates(strong_candidates)
        if strong_candidates['account_id'].isin(cross_facility_collisions.index).any():
            add_proposal('REVIEW_ACCOUNT_COLLISION', facility['name'], slug, 'CRM account matches multiple website facilities.', [], facility_evidence(facility, candidates), 'REVIEW_REQUIRED', True)
            continue
        if len(strong_candidates) > 1:
            handle_duplicate_group(facility, strong_candidates)
            continue
        if len(strong_candidates) == 1:
            candidate = strong_candidates.iloc[0].to_dict()
            if not candidate['exact_address'] and (not (candidate['same_name'] and (candidate['same_phone'] or candidate['administrator_name_match']))):
                resolved_account_ids.add(candidate['account_id'])
                add_proposal('REVIEW_ADDRESS_VARIATION', facility['name'], slug, 'Address variation lacks sufficient corroboration.', [], facility_evidence(facility, candidates), 'REVIEW_REQUIRED', True)
            else:
                handle_single_match(facility, candidate, candidates)
            continue
        po_box_candidates = candidates[candidates['is_po_box'] & candidates['same_name'] & candidates['same_phone'] & candidates['same_city'] & candidates['same_state'] & candidates['same_zip'] & candidates['compatible_care']]
        if len(po_box_candidates) == 1:
            handle_single_match(facility, po_box_candidates.iloc[0].to_dict(), candidates)
            continue
        plausible_candidates = candidates[candidates['same_city'] & candidates['same_state'] & (candidates['same_name'] | candidates['same_phone'] | candidates['administrator_name_match'] | candidates['name_similarity'].ge(70)) | candidates['same_phone'] | candidates['administrator_name_match']]
        if not plausible_candidates.empty:
            add_proposal('REVIEW_POSSIBLE_EXISTING_ACCOUNT', facility['name'], slug, 'Unresolved CRM identity evidence prevents safe creation.', [], facility_evidence(facility, candidates), 'REVIEW_REQUIRED', True)
            continue
        new_note = f"Facility identified on the official Bellhaven website. Source: {facility['facility_url']}. Care offerings: {', '.join(facility['care_offerings'])}."
        add_proposal('CREATE_NEW', facility['name'], slug, 'No reliable existing CRM facility match. Geographic or same-city-only conflicts are retained as evidence for reviewer inspection.', [create_operation(facility, new_note)], facility_evidence(facility, candidates), 'HIGH' if candidates.empty else 'REVIEW_REQUIRED', not candidates.empty)
    for account in crm_matching_pool.to_dict(orient='records'):
        if account['parent_id'] != BELLHAVEN_PARENT_ID:
            continue
        if account['account_id'] in resolved_account_ids:
            continue
        if account['status'] == 'Inactive':
            continue
        if account.get('chow_current_account') or account.get('duplicate_of_account'):
            continue
        related_candidates = enriched_candidates_df[enriched_candidates_df['account_id'] == account['account_id']]
        if not related_candidates.empty:
            continue
        evidence = {'account_id': account['account_id'], 'crm_name': account['name'], 'crm_address': account['billing_street'], 'crm_city': account['billing_city'], 'crm_state': account['billing_state'], 'crm_zip': account['billing_zip'], 'lifetime_revenue': account['lifetime_revenue'], 'outstanding_ar': account['outstanding_ar'], 'website_roster_count': len(facility_df), 'homepage_count': advertised_count, 'directory_url': DIRECTORY_URL}
        same_address_accounts = crm_matching_pool[crm_matching_pool['address_key'].eq(account['address_key']) & crm_matching_pool['account_id'].ne(account['account_id']) & crm_matching_pool['address_key'].ne('')]
        evidence['same_address_crm_accounts'] = same_address_accounts[['account_id', 'name', 'parent_name', 'status', 'lifetime_revenue', 'outstanding_ar']].to_dict(orient='records')
        if requires_chow(account):
            add_proposal('OFF_WEBSITE_FINANCIAL_REVIEW', account['name'], None, 'Account is absent from the complete website roster and has historical revenue and outstanding AR. Possible ownership transition requires confirmation. Preserve the account unchanged.', [], evidence, 'REVIEW_REQUIRED', True)
        else:
            note = 'Ownership review required: facility not found in the reconciled official Bellhaven website roster. Absence alone does not establish divestiture.'
            changes = {'status': 'Needs Review', 'note': append_note(account['note'], note)}
            operation = patch_operation(account, changes)
            if operation['payload']:
                add_proposal('OFF_WEBSITE_REVIEW', account['name'], None, 'Facility is absent from the complete website roster. Flag for investigation without removing the parent relationship.', [operation], evidence, 'REVIEW_REQUIRED', True)
    proposal_ids = [proposal['proposal_id'] for proposal in proposals]
    if len(proposal_ids) != len(set(proposal_ids)):
        raise ValueError('Duplicate proposal identifiers detected.')
    for proposal in proposals:
        if proposal['action'] == 'CHOW':
            operations = proposal['operations']
            if len(operations) != 2:
                raise ValueError('Invalid CHOW operation count.')
            if operations[0]['method'] != 'POST':
                raise ValueError('CHOW successor must be created first.')
            if operations[1]['method'] != 'PATCH':
                raise ValueError('CHOW historical linkage missing.')
            if set(operations[1]['payload']) != {'chow_current_account'}:
                raise ValueError('Historical CHOW account protection failed.')
        for operation in proposal['operations']:
            forbidden_fields = {'lifetime_revenue', 'outstanding_ar', 'created_by_candidate', 'updated_at', 'account_id', 'parent_name'}
            if forbidden_fields.intersection(operation['payload']):
                raise ValueError('Forbidden field modification detected.')
            if operation['method'] not in {'POST', 'PATCH'}:
                raise ValueError('Unsupported write operation.')
            if operation['method'] == 'PATCH':
                if operation['account_id'] not in ACCOUNT_LOOKUP:
                    raise ValueError('Unknown target account.')
                original = ACCOUNT_LOOKUP[operation['account_id']]
                if 'parent_id' in operation['payload'] and operation['payload']['parent_id'] != original['parent_id'] and requires_chow(original):
                    raise ValueError('Unsafe direct reparenting detected.')
                if operation['payload'].get('status') == 'Inactive':
                    revenue, ar = financial_values(original)
                    if revenue > 0 or ar > 0:
                        raise ValueError('Financially protected duplicate cannot be automatically inactivated.')
                    if not operation['payload'].get('duplicate_of_account'):
                        raise ValueError('Duplicate survivor link missing.')
    write_targets = []
    for proposal in proposals:
        for operation in proposal['operations']:
            if operation['method'] == 'PATCH':
                write_targets.append(operation['account_id'])
    target_counts = Counter(write_targets)
    conflicting_targets = [account_id for account_id, count in target_counts.items() if count > 1]
    if conflicting_targets:
        raise ValueError(f'Conflicting CRM write targets: {conflicting_targets}')
    covered_slugs = {proposal['facility_slug'] for proposal in proposals if proposal['facility_slug']}
    covered_slugs.update((facility['facility_slug'] for facility in facility_norm.to_dict(orient='records') if facility['name'] in {record['facility'] for record in no_action_records}))
    if covered_slugs != set(facility_norm['facility_slug']):
        raise ValueError('Incomplete facility reconciliation coverage.')
    return {"accounts": accounts, "facilities": facility_df.to_dict(orient="records"), "contacts": contacts, "proposals": proposals, "no_action": no_action_records}


def sync(token, db_path=DB_PATH, *, preview=False):
    """Fresh read-only reconciliation. Preview does not change SQLite either."""
    db_path = Path(db_path)
    if not preview:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        initialize_ledger(db_path)
    snapshot = build_snapshot(token)
    incoming = snapshot["proposals"]
    if preview:
        existing = {}
        if db_path.is_file():
            with ledger_connection(db_path) as con:
                existing = {r["proposal_id"]: r["decision_status"] for r in con.execute("SELECT proposal_id,decision_status FROM proposals")}
        result = {"incoming": len(incoming), "inserted": 0, "existing": sum(p["proposal_id"] in existing for p in incoming), "new_candidates": sum(p["proposal_id"] not in existing for p in incoming)}
    else:
        result = register_proposals(incoming, db_path)
        existing = dict(zip(get_review_queue(db_path)["proposal_id"], get_review_queue(db_path)["decision_status"]))
    result.update({"crm_accounts": len(snapshot["accounts"]), "website_facilities": len(snapshot["facilities"]), "contacts": len(snapshot["contacts"]), "no_action_facilities": len(snapshot["no_action"]), "crm_writes": 0, "preview": preview, "proposals": [{"proposal_id": p["proposal_id"], "subject": p["subject"], "action": p["action"], "decision": existing.get(p["proposal_id"], "NEW")} for p in incoming]})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    print(json.dumps(sync(os.environ.get("BELLHAVEN_API_TOKEN"), args.db, preview=args.preview), indent=2))

if __name__ == "__main__":
    main()
