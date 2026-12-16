"""
Campus-Based Document Transaction and Monitoring System (EVSU-OC DTMS)
Eastern Visayas State University - Ormoc Campus
Flask REST API Server & Supabase PostgreSQL Integration
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from postgrest.exceptions import APIError
from supabase import Client, create_client

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "evsu-oc-dtms-dev-secret-key")

# Philippine Standard Time (UTC+8, no DST) avoids Windows tzdata dependency issues
PH_TZ = timezone(timedelta(hours=8))

VALID_DIRECTIONS = ("Incoming", "Outgoing", "Internal")
VALID_DOCUMENT_TYPES = (
    "Memorandum",
    "Office Order",
    "Letter",
    "Indorsement",
    "Purchase Request",
    "Voucher/Payroll",
    "Report",
    "Other",
)
VALID_STATUSES = ("Received", "Pending", "Forwarded", "Acknowledged", "Completed")
ACTION_NEEDED_STATUSES = ("Received", "Pending", "Forwarded")

DEFAULT_ACTION_BY_STATUS = {
    "Received": "Received at Office",
    "Pending": "Marked Pending for Review",
    "Forwarded": "Forwarded to Office",
    "Acknowledged": "Acknowledged Receipt",
    "Completed": "Completed & Released",
}

OFFICE_SORT_ORDER = {
    "OCD": 1,
    "REG": 2,
    "HRMO": 3,
    "ACCT": 4,
    "BUDG": 5,
    "CASH": 6,
    "PROC": 7,
    "SASO": 8,
    "ITD": 9,
    "ENGD": 10,
    "BMD": 11,
    "TED": 12,
    "INDT": 13,
    "RDE": 14,
    "QAAC": 15,
    "EXT": 99,
}

# Explicit FK disambiguation for PostgREST joins
CONTACTS_SELECT = (
    "*, "
    "office:offices!fk_contacts_office(id, code, name, category)"
)

DOCUMENTS_SELECT = (
    "*, "
    "sender:contacts!fk_documents_sender(id, full_name, designation, office_id, external_organization, is_staff), "
    "recipient:contacts!fk_documents_recipient(id, full_name, designation, office_id, external_organization, is_staff), "
    "assigned_personnel:contacts!fk_documents_assigned_personnel(id, full_name, designation, office_id, is_staff), "
    "originating_office:offices!fk_documents_originating_office(id, code, name, category), "
    "current_office:offices!fk_documents_current_office(id, code, name, category)"
)

TRANSACTIONS_SELECT = (
    "*, "
    "document:documents!fk_transactions_document(id, reference_no, subject, document_type, direction, status), "
    "from_office:offices!fk_transactions_from_office(id, code, name, category), "
    "to_office:offices!fk_transactions_to_office(id, code, name, category), "
    "handled_by:contacts!fk_transactions_handled_by(id, full_name, designation, office_id, is_staff)"
)

_supabase_client: Client | None = None


class AppError(Exception):
    """Base application exception carrying an HTTP status and machine code."""

    def __init__(self, message: str, status_code: int = 400, code: str = "BAD_REQUEST", details: Any = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details


class ValidationError(AppError):
    def __init__(self, message: str, details: Any = None):
        super().__init__(message, status_code=400, code="VALIDATION_ERROR", details=details)


class NotFoundError(AppError):
    def __init__(self, message: str = "Resource not found."):
        super().__init__(message, status_code=404, code="NOT_FOUND")


class ConfigurationError(AppError):
    def __init__(self, message: str):
        super().__init__(message, status_code=503, code="SUPABASE_NOT_CONFIGURED")


def normalize_supabase_url(raw_url: str | None) -> str:
    """Strip trailing slashes and /rest/v1 suffixes if pasted from Supabase API docs."""
    url = (raw_url or "").strip().rstrip("/")
    url = re.sub(r"/rest/v1$", "", url, flags=re.IGNORECASE)
    return url


def get_supabase() -> Client:
    """Return a lazily initialized Supabase client, raising ConfigurationError if unset."""
    global _supabase_client
    if _supabase_client is not None:
        return _supabase_client

    url = normalize_supabase_url(os.getenv("SUPABASE_URL"))
    key = (os.getenv("SUPABASE_KEY") or "").strip()

    if (
        not url
        or not key
        or "your-project-ref" in url
        or "your-supabase" in key
        or not url.startswith(("http://", "https://"))
    ):
        raise ConfigurationError(
            "Supabase credentials are missing or still using placeholder values. "
            "Set SUPABASE_URL and SUPABASE_KEY in .env."
        )

    _supabase_client = create_client(url, key)
    return _supabase_client


def reset_supabase_client() -> None:
    """Clear the cached Supabase client (useful for testing or re-configuration)."""
    global _supabase_client
    _supabase_client = None


def handle_api_error(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator providing consistent JSON error responses across all REST routes."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except AppError as exc:
            payload: dict[str, Any] = {"error": exc.message, "code": exc.code}
            if exc.details is not None:
                payload["details"] = exc.details
            return jsonify(payload), exc.status_code
        except APIError as exc:
            pg_code = getattr(exc, "code", None) or ""
            msg = getattr(exc, "message", None) or str(exc)
            if pg_code == "PGRST205" or "Could not find the table" in msg:
                return (
                    jsonify(
                        {
                            "error": "Database tables are not initialized in Supabase yet. Please run schema.sql in the Supabase SQL Editor.",
                            "code": "SCHEMA_NOT_INITIALIZED",
                            "details": msg,
                        }
                    ),
                    503,
                )
            if pg_code == "23505":
                return (
                    jsonify(
                        {
                            "error": "A record with that unique identifier or reference number already exists.",
                            "code": "DUPLICATE_RECORD",
                            "details": msg,
                        }
                    ),
                    409,
                )
            if pg_code == "23503":
                return (
                    jsonify(
                        {
                            "error": "Referenced office or contact record was not found.",
                            "code": "INVALID_REFERENCE",
                            "details": msg,
                        }
                    ),
                    400,
                )
            if pg_code == "23514" or pg_code == "22P02":
                return (
                    jsonify(
                        {
                            "error": "Submitted field value failed database constraint validation.",
                            "code": "CONSTRAINT_VIOLATION",
                            "details": msg,
                        }
                    ),
                    400,
                )
            if pg_code == "42501":
                return (
                    jsonify(
                        {
                            "error": "Supabase Row-Level Security blocked this operation. Verify RLS policies from schema.sql.",
                            "code": "PERMISSION_DENIED",
                            "details": msg,
                        }
                    ),
                    403,
                )
            return (
                jsonify(
                    {
                        "error": f"Supabase API error: {msg}",
                        "code": pg_code or "SUPABASE_API_ERROR",
                    }
                ),
                502,
            )
        except Exception as exc:
            return jsonify({"error": f"Unexpected server error: {exc}", "code": "INTERNAL_ERROR"}), 500

    return wrapper


def clean_str(val: Any) -> str | None:
    if val is None:
        return None
    text = str(val).strip()
    return text if text else None


def clean_uuid(val: Any, field_name: str) -> str | None:
    text = clean_str(val)
    if text is None:
        return None
    try:
        return str(uuid.UUID(text))
    except ValueError as exc:
        raise ValidationError(f"Invalid UUID format for '{field_name}'.") from exc


def require_uuid(val: Any, field_name: str) -> str:
    parsed = clean_uuid(val, field_name)
    if parsed is None:
        raise ValidationError(f"'{field_name}' is required.")
    return parsed


def parse_bool(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        lowered = val.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    return bool(val)


def parse_iso_datetime(val: Any, default_now: bool = True) -> str | None:
    text = clean_str(val)
    if text is None:
        return datetime.now(PH_TZ).isoformat() if default_now else None

    normalized = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValidationError(f"Invalid date/time format: '{text}'. Expected ISO-8601 format.") from exc

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=PH_TZ)
    return dt.isoformat()


def get_json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if data is None or not isinstance(data, dict):
        raise ValidationError("Request body must be a valid JSON object.")
    return data


def generate_reference_no(client: Client) -> str:
    """Generate a unique EVSU-OC-YYYY-MMDD-HHMMSS reference number."""
    base_dt = datetime.now(PH_TZ)
    for offset_sec in range(10):
        candidate = (base_dt + timedelta(seconds=offset_sec)).strftime("EVSU-OC-%Y-%m%d-%H%M%S")
        existing = (
            client.table("documents")
            .select("id")
            .eq("reference_no", candidate)
            .limit(1)
            .execute()
        )
        if not existing.data:
            return candidate
    return f"{base_dt.strftime('EVSU-OC-%Y-%m%d-%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"


def sort_offices(offices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        offices,
        key=lambda o: (OFFICE_SORT_ORDER.get(o.get("code", ""), 50), o.get("name", "")),
    )


def fetch_enriched_document(client: Client, doc_id: str) -> dict[str, Any] | None:
    resp = client.table("documents").select(DOCUMENTS_SELECT).eq("id", doc_id).limit(1).execute()
    return resp.data[0] if resp.data else None


def fetch_enriched_contact(client: Client, contact_id: str) -> dict[str, Any] | None:
    resp = client.table("contacts").select(CONTACTS_SELECT).eq("id", contact_id).limit(1).execute()
    return resp.data[0] if resp.data else None


def fetch_enriched_transaction(client: Client, tx_id: str) -> dict[str, Any] | None:
    resp = client.table("document_transactions").select(TRANSACTIONS_SELECT).eq("id", tx_id).limit(1).execute()
    return resp.data[0] if resp.data else None


def matches_search(record: dict[str, Any], query: str, fields: list[str]) -> bool:
    """Case-insensitive substring match across flat and dotted nested dict fields."""
    needle = query.lower()
    for path in fields:
        curr: Any = record
        for part in path.split("."):
            if isinstance(curr, dict):
                curr = curr.get(part)
            else:
                curr = None
                break
        if curr is not None and needle in str(curr).lower():
            return True
    return False


# -----------------------------------------------------------------------------
# WEB FRONTEND & DIAGNOSTICS
# -----------------------------------------------------------------------------
@app.route("/")
def index() -> str:
    return render_template("index.html")


@app.route("/api/health", methods=["GET"])
def health_check() -> Any:
    try:
        client = get_supabase()
        resp = client.table("offices").select("id", count="exact").limit(1).execute()
        return jsonify(
            {
                "ok": True,
                "configured": True,
                "schema_ready": True,
                "office_count": resp.count if resp.count is not None else len(resp.data or []),
            }
        )
    except ConfigurationError as exc:
        return jsonify({"ok": False, "configured": False, "schema_ready": False, "code": exc.code, "error": exc.message}), 200
    except APIError as exc:
        msg = getattr(exc, "message", None) or str(exc)
        pg_code = getattr(exc, "code", None) or ""
        return jsonify(
            {
                "ok": False,
                "configured": True,
                "schema_ready": False,
                "code": "SCHEMA_NOT_INITIALIZED" if pg_code == "PGRST205" else (pg_code or "SUPABASE_API_ERROR"),
                "error": (
                    "Supabase connected, but DTMS tables were not found. Run schema.sql in your Supabase SQL Editor."
                    if pg_code == "PGRST205"
                    else msg
                ),
            }
        ), 200
    except Exception as exc:
        return jsonify({"ok": False, "configured": True, "schema_ready": False, "code": "CONNECTION_ERROR", "error": str(exc)}), 200


# -----------------------------------------------------------------------------
# DASHBOARD KPI SUMMARY
# -----------------------------------------------------------------------------
@app.route("/api/dashboard", methods=["GET"])
@handle_api_error
def get_dashboard() -> Any:
    client = get_supabase()

    docs_resp = (
        client.table("documents")
        .select("id, status, direction, current_office_id, updated_at")
        .limit(5000)
        .execute()
    )
    docs = docs_resp.data or []

    offices_resp = client.table("offices").select("id, code, name, category").limit(500).execute()
    offices = sort_offices(offices_resp.data or [])

    contacts_resp = client.table("contacts").select("id, is_staff", count="exact").limit(5000).execute()
    contacts_list = contacts_resp.data or []

    tx_resp = (
        client.table("document_transactions")
        .select(TRANSACTIONS_SELECT, count="exact")
        .order("transaction_date", desc=True)
        .order("created_at", desc=True)
        .limit(6)
        .execute()
    )

    status_counts = {status: 0 for status in VALID_STATUSES}
    direction_counts = {direction: 0 for direction in VALID_DIRECTIONS}
    office_active_map: dict[str, int] = {}
    office_total_map: dict[str, int] = {}

    for doc in docs:
        st = doc.get("status")
        if st in status_counts:
            status_counts[st] += 1
        direction = doc.get("direction")
        if direction in direction_counts:
            direction_counts[direction] += 1
        oid = doc.get("current_office_id")
        if oid:
            office_total_map[oid] = office_total_map.get(oid, 0) + 1
            if st in ACTION_NEEDED_STATUSES:
                office_active_map[oid] = office_active_map.get(oid, 0) + 1

    action_needed = sum(status_counts[s] for s in ACTION_NEEDED_STATUSES)
    staff_count = sum(1 for c in contacts_list if c.get("is_staff"))

    office_breakdown = [
        {
            "id": o["id"],
            "code": o["code"],
            "name": o["name"],
            "category": o.get("category"),
            "active_count": office_active_map.get(o["id"], 0),
            "total_count": office_total_map.get(o["id"], 0),
        }
        for o in offices
    ]

    return jsonify(
        {
            "total_documents": len(docs),
            "action_needed": action_needed,
            "status_counts": status_counts,
            "direction_counts": direction_counts,
            "total_offices": len(offices),
            "total_contacts": len(contacts_list),
            "staff_count": staff_count,
            "external_count": len(contacts_list) - staff_count,
            "total_transactions": tx_resp.count if tx_resp.count is not None else len(tx_resp.data or []),
            "recent_transactions": tx_resp.data or [],
            "office_breakdown": office_breakdown,
        }
    )


# -----------------------------------------------------------------------------
# OFFICES DIRECTORY (READ)
# -----------------------------------------------------------------------------
@app.route("/api/offices", methods=["GET"])
@handle_api_error
def list_offices() -> Any:
    client = get_supabase()
    query = client.table("offices").select("*")

    category = clean_str(request.args.get("category"))
    if category:
        query = query.eq("category", category)

    resp = query.limit(500).execute()
    offices = sort_offices(resp.data or [])

    search = clean_str(request.args.get("search"))
    if search:
        offices = [o for o in offices if matches_search(o, search, ["code", "name", "category"])]

    return jsonify({"offices": offices, "count": len(offices)})


# -----------------------------------------------------------------------------
# CONTACTS & STAFF DIRECTORY (CRUD)
# -----------------------------------------------------------------------------
@app.route("/api/contacts", methods=["GET"])
@handle_api_error
def list_contacts() -> Any:
    client = get_supabase()
    query = client.table("contacts").select(CONTACTS_SELECT)

    is_staff_param = clean_str(request.args.get("is_staff"))
    if is_staff_param is not None:
        query = query.eq("is_staff", parse_bool(is_staff_param))

    office_id = clean_uuid(request.args.get("office_id"), "office_id")
    if office_id:
        query = query.eq("office_id", office_id)

    resp = query.order("is_staff", desc=True).order("full_name", desc=False).limit(2000).execute()
    contacts = resp.data or []

    search = clean_str(request.args.get("search"))
    if search:
        contacts = [
            c
            for c in contacts
            if matches_search(
                c,
                search,
                [
                    "full_name",
                    "designation",
                    "email",
                    "phone",
                    "external_organization",
                    "office.code",
                    "office.name",
                ],
            )
        ]

    return jsonify({"contacts": contacts, "count": len(contacts)})


@app.route("/api/contacts", methods=["POST"])
@handle_api_error
def create_contact() -> Any:
    data = get_json_body()
    full_name = clean_str(data.get("full_name"))
    if not full_name:
        raise ValidationError("Full name is required.")

    is_staff = parse_bool(data.get("is_staff"), default=True)
    office_id = clean_uuid(data.get("office_id"), "office_id")

    payload = {
        "full_name": full_name,
        "designation": clean_str(data.get("designation")),
        "email": clean_str(data.get("email")),
        "phone": clean_str(data.get("phone")),
        "office_id": office_id,
        "external_organization": clean_str(data.get("external_organization")),
        "is_staff": is_staff,
    }

    client = get_supabase()
    resp = client.table("contacts").insert(payload).execute()
    if not resp.data:
        raise AppError("Failed to create contact record.", status_code=500, code="INSERT_FAILED")

    enriched = fetch_enriched_contact(client, resp.data[0]["id"]) or resp.data[0]
    return jsonify({"contact": enriched, "message": "Contact added successfully."}), 201


@app.route("/api/contacts/<contact_id>", methods=["PUT"])
@handle_api_error
def update_contact(contact_id: str) -> Any:
    valid_id = require_uuid(contact_id, "contact_id")
    data = get_json_body()

    client = get_supabase()
    existing = fetch_enriched_contact(client, valid_id)
    if not existing:
        raise NotFoundError("Contact record not found.")

    update_fields: dict[str, Any] = {}
    if "full_name" in data:
        full_name = clean_str(data.get("full_name"))
        if not full_name:
            raise ValidationError("Full name cannot be empty.")
        update_fields["full_name"] = full_name

    if "designation" in data:
        update_fields["designation"] = clean_str(data.get("designation"))
    if "email" in data:
        update_fields["email"] = clean_str(data.get("email"))
    if "phone" in data:
        update_fields["phone"] = clean_str(data.get("phone"))
    if "office_id" in data:
        update_fields["office_id"] = clean_uuid(data.get("office_id"), "office_id")
    if "external_organization" in data:
        update_fields["external_organization"] = clean_str(data.get("external_organization"))
    if "is_staff" in data:
        update_fields["is_staff"] = parse_bool(data.get("is_staff"), default=True)

    if not update_fields:
        raise ValidationError("No valid fields provided for contact update.")

    client.table("contacts").update(update_fields).eq("id", valid_id).execute()
    enriched = fetch_enriched_contact(client, valid_id)
    return jsonify({"contact": enriched, "message": "Contact updated successfully."})


@app.route("/api/contacts/<contact_id>", methods=["DELETE"])
@handle_api_error
def delete_contact(contact_id: str) -> Any:
    valid_id = require_uuid(contact_id, "contact_id")
    client = get_supabase()

    resp = client.table("contacts").delete().eq("id", valid_id).execute()
    if not resp.data:
        raise NotFoundError("Contact record not found.")

    return jsonify({"message": "Contact deleted successfully.", "id": valid_id})


# -----------------------------------------------------------------------------
# DOCUMENTS REGISTRY & MONITORING (CRUD + SEARCH/FILTERS)
# -----------------------------------------------------------------------------
@app.route("/api/documents", methods=["GET"])
@handle_api_error
def list_documents() -> Any:
    client = get_supabase()
    query = client.table("documents").select(DOCUMENTS_SELECT)

    status = clean_str(request.args.get("status"))
    action_needed = clean_str(request.args.get("action_needed"))

    if action_needed and parse_bool(action_needed, False):
        query = query.in_("status", list(ACTION_NEEDED_STATUSES))
    elif status:
        if status == "ACTION_NEEDED":
            query = query.in_("status", list(ACTION_NEEDED_STATUSES))
        elif status in VALID_STATUSES:
            query = query.eq("status", status)
        else:
            raise ValidationError(f"Invalid status filter: '{status}'.")

    direction = clean_str(request.args.get("direction"))
    if direction:
        if direction not in VALID_DIRECTIONS:
            raise ValidationError(f"Invalid direction filter: '{direction}'.")
        query = query.eq("direction", direction)

    document_type = clean_str(request.args.get("document_type"))
    if document_type:
        if document_type not in VALID_DOCUMENT_TYPES:
            raise ValidationError(f"Invalid document_type filter: '{document_type}'.")
        query = query.eq("document_type", document_type)

    office_id = clean_uuid(request.args.get("office_id"), "office_id")
    office_scope = clean_str(request.args.get("office_scope")) or "current"
    if office_id:
        if office_scope == "originating":
            query = query.eq("originating_office_id", office_id)
        elif office_scope == "any":
            query = query.or_(f"current_office_id.eq.{office_id},originating_office_id.eq.{office_id}")
        else:
            query = query.eq("current_office_id", office_id)

    resp = (
        query.order("date_received_or_sent", desc=True)
        .order("created_at", desc=True)
        .limit(2000)
        .execute()
    )
    documents = resp.data or []

    search = clean_str(request.args.get("search"))
    if search:
        documents = [
            d
            for d in documents
            if matches_search(
                d,
                search,
                [
                    "reference_no",
                    "subject",
                    "description",
                    "document_type",
                    "direction",
                    "status",
                    "sender.full_name",
                    "sender.external_organization",
                    "recipient.full_name",
                    "assigned_personnel.full_name",
                    "originating_office.code",
                    "originating_office.name",
                    "current_office.code",
                    "current_office.name",
                ],
            )
        ]

    return jsonify({"documents": documents, "count": len(documents)})


@app.route("/api/documents/<doc_id>", methods=["GET"])
@handle_api_error
def get_document(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    client = get_supabase()
    doc = fetch_enriched_document(client, valid_id)
    if not doc:
        raise NotFoundError("Document not found.")
    return jsonify({"document": doc})


@app.route("/api/documents", methods=["POST"])
@handle_api_error
def create_document() -> Any:
    data = get_json_body()
    client = get_supabase()

    subject = clean_str(data.get("subject"))
    if not subject:
        raise ValidationError("Document subject is required.")

    direction = clean_str(data.get("direction")) or "Incoming"
    if direction not in VALID_DIRECTIONS:
        raise ValidationError(f"Direction must be one of: {', '.join(VALID_DIRECTIONS)}.")

    document_type = clean_str(data.get("document_type")) or "Memorandum"
    if document_type not in VALID_DOCUMENT_TYPES:
        raise ValidationError(f"Document type must be one of: {', '.join(VALID_DOCUMENT_TYPES)}.")

    status = clean_str(data.get("status")) or "Received"
    if status not in VALID_STATUSES:
        raise ValidationError(f"Status must be one of: {', '.join(VALID_STATUSES)}.")

    reference_no = clean_str(data.get("reference_no")) or generate_reference_no(client)
    description = clean_str(data.get("description"))

    sender_id = clean_uuid(data.get("sender_id"), "sender_id")
    recipient_id = clean_uuid(data.get("recipient_id"), "recipient_id")
    originating_office_id = clean_uuid(data.get("originating_office_id"), "originating_office_id")
    current_office_id = clean_uuid(data.get("current_office_id"), "current_office_id") or originating_office_id
    assigned_personnel_id = clean_uuid(data.get("assigned_personnel_id"), "assigned_personnel_id")
    handled_by_id = clean_uuid(data.get("handled_by_id"), "handled_by_id")

    date_received_or_sent = parse_iso_datetime(data.get("date_received_or_sent"), default_now=True)

    doc_payload = {
        "reference_no": reference_no,
        "direction": direction,
        "document_type": document_type,
        "subject": subject,
        "description": description,
        "sender_id": sender_id,
        "recipient_id": recipient_id,
        "originating_office_id": originating_office_id,
        "current_office_id": current_office_id,
        "assigned_personnel_id": assigned_personnel_id,
        "status": status,
        "date_received_or_sent": date_received_or_sent,
    }

    doc_resp = client.table("documents").insert(doc_payload).execute()
    if not doc_resp.data:
        raise AppError("Failed to register document.", status_code=500, code="INSERT_FAILED")

    new_doc_id = doc_resp.data[0]["id"]

    # Automatically create initial transaction log entry on registration
    initial_action = clean_str(data.get("initial_action_type")) or "Document Registered"
    initial_remarks = (
        clean_str(data.get("initial_remarks"))
        or f"Initial {direction.lower()} {document_type.lower()} registration logged in EVSU-OC DTMS."
    )
    tx_payload = {
        "document_id": new_doc_id,
        "action_type": initial_action,
        "from_office_id": originating_office_id,
        "to_office_id": current_office_id,
        "status_after": status,
        "handled_by_id": handled_by_id or assigned_personnel_id or recipient_id,
        "transaction_date": date_received_or_sent,
        "remarks": initial_remarks,
    }

    try:
        tx_resp = client.table("document_transactions").insert(tx_payload).execute()
    except Exception:
        # Roll back orphan document if initial transaction creation fails
        client.table("documents").delete().eq("id", new_doc_id).execute()
        raise

    enriched_doc = fetch_enriched_document(client, new_doc_id) or doc_resp.data[0]
    enriched_tx = (
        fetch_enriched_transaction(client, tx_resp.data[0]["id"])
        if tx_resp.data
        else None
    )

    return (
        jsonify(
            {
                "document": enriched_doc,
                "transaction": enriched_tx,
                "message": "Document registered and initial transaction logged.",
            }
        ),
        201,
    )


@app.route("/api/documents/<doc_id>", methods=["PUT"])
@handle_api_error
def update_document(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    data = get_json_body()
    client = get_supabase()

    existing = fetch_enriched_document(client, valid_id)
    if not existing:
        raise NotFoundError("Document not found.")

    update_fields: dict[str, Any] = {}

    if "reference_no" in data:
        ref = clean_str(data.get("reference_no"))
        if not ref:
            raise ValidationError("Reference number cannot be empty.")
        update_fields["reference_no"] = ref

    if "subject" in data:
        subject = clean_str(data.get("subject"))
        if not subject:
            raise ValidationError("Document subject cannot be empty.")
        update_fields["subject"] = subject

    if "direction" in data:
        direction = clean_str(data.get("direction"))
        if direction not in VALID_DIRECTIONS:
            raise ValidationError(f"Direction must be one of: {', '.join(VALID_DIRECTIONS)}.")
        update_fields["direction"] = direction

    if "document_type" in data:
        document_type = clean_str(data.get("document_type"))
        if document_type not in VALID_DOCUMENT_TYPES:
            raise ValidationError(f"Document type must be one of: {', '.join(VALID_DOCUMENT_TYPES)}.")
        update_fields["document_type"] = document_type

    if "status" in data:
        status = clean_str(data.get("status"))
        if status not in VALID_STATUSES:
            raise ValidationError(f"Status must be one of: {', '.join(VALID_STATUSES)}.")
        update_fields["status"] = status

    if "description" in data:
        update_fields["description"] = clean_str(data.get("description"))

    for fk_field in (
        "sender_id",
        "recipient_id",
        "originating_office_id",
        "current_office_id",
        "assigned_personnel_id",
    ):
        if fk_field in data:
            update_fields[fk_field] = clean_uuid(data.get(fk_field), fk_field)

    if "date_received_or_sent" in data:
        parsed_dt = parse_iso_datetime(data.get("date_received_or_sent"), default_now=False)
        if parsed_dt is None:
            raise ValidationError("date_received_or_sent cannot be empty.")
        update_fields["date_received_or_sent"] = parsed_dt

    if not update_fields:
        raise ValidationError("No valid document fields provided for update.")

    update_fields["updated_at"] = datetime.now(PH_TZ).isoformat()
    client.table("documents").update(update_fields).eq("id", valid_id).execute()
    enriched_doc = fetch_enriched_document(client, valid_id)
    return jsonify({"document": enriched_doc, "message": "Document updated successfully."})


@app.route("/api/documents/<doc_id>", methods=["DELETE"])
@handle_api_error
def delete_document(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    client = get_supabase()

    resp = client.table("documents").delete().eq("id", valid_id).execute()
    if not resp.data:
        raise NotFoundError("Document not found.")

    return jsonify({"message": "Document and its transaction history deleted.", "id": valid_id})


# -----------------------------------------------------------------------------
# DOCUMENT ROUTING, RECEIVING & RELEASE CONFIRMATION
# -----------------------------------------------------------------------------
@app.route("/api/documents/<doc_id>/route", methods=["POST"])
@handle_api_error
def route_document(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    data = get_json_body()
    client = get_supabase()

    existing = fetch_enriched_document(client, valid_id)
    if not existing:
        raise NotFoundError("Document not found.")

    status_after = clean_str(data.get("status_after"))
    if not status_after or status_after not in VALID_STATUSES:
        raise ValidationError(f"status_after is required and must be one of: {', '.join(VALID_STATUSES)}.")

    from_office_id = (
        clean_uuid(data.get("from_office_id"), "from_office_id")
        if "from_office_id" in data and clean_str(data.get("from_office_id"))
        else existing.get("current_office_id")
    )
    to_office_id = clean_uuid(data.get("to_office_id"), "to_office_id") or existing.get("current_office_id")
    handled_by_id = clean_uuid(data.get("handled_by_id"), "handled_by_id")

    if "assigned_personnel_id" in data:
        next_assigned_id = clean_uuid(data.get("assigned_personnel_id"), "assigned_personnel_id")
    else:
        next_assigned_id = existing.get("assigned_personnel_id")

    action_type = clean_str(data.get("action_type")) or DEFAULT_ACTION_BY_STATUS[status_after]
    transaction_date = parse_iso_datetime(data.get("transaction_date"), default_now=True)
    remarks = clean_str(data.get("remarks"))

    prev_doc_state = {
        "status": existing.get("status"),
        "current_office_id": existing.get("current_office_id"),
        "assigned_personnel_id": existing.get("assigned_personnel_id"),
    }

    doc_update = {
        "status": status_after,
        "current_office_id": to_office_id,
        "assigned_personnel_id": next_assigned_id,
        "updated_at": datetime.now(PH_TZ).isoformat(),
    }
    client.table("documents").update(doc_update).eq("id", valid_id).execute()

    tx_payload = {
        "document_id": valid_id,
        "action_type": action_type,
        "from_office_id": from_office_id,
        "to_office_id": to_office_id,
        "status_after": status_after,
        "handled_by_id": handled_by_id,
        "transaction_date": transaction_date,
        "remarks": remarks,
    }

    try:
        tx_resp = client.table("document_transactions").insert(tx_payload).execute()
    except Exception:
        # Restore previous document state if transaction insert fails
        client.table("documents").update(prev_doc_state).eq("id", valid_id).execute()
        raise

    enriched_doc = fetch_enriched_document(client, valid_id)
    enriched_tx = (
        fetch_enriched_transaction(client, tx_resp.data[0]["id"])
        if tx_resp.data
        else None
    )

    return (
        jsonify(
            {
                "document": enriched_doc,
                "transaction": enriched_tx,
                "message": "Document transaction recorded and status updated.",
            }
        ),
        201,
    )


# -----------------------------------------------------------------------------
# TRANSACTION HISTORY (PER-DOCUMENT TIMELINE & CAMPUS-WIDE AUDIT LOG)
# -----------------------------------------------------------------------------
@app.route("/api/documents/<doc_id>/transactions", methods=["GET"])
@handle_api_error
def get_document_transactions(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    client = get_supabase()

    doc = fetch_enriched_document(client, valid_id)
    if not doc:
        raise NotFoundError("Document not found.")

    order_dir = (clean_str(request.args.get("order")) or "asc").lower()
    is_desc = order_dir == "desc"

    resp = (
        client.table("document_transactions")
        .select(TRANSACTIONS_SELECT)
        .eq("document_id", valid_id)
        .order("transaction_date", desc=is_desc)
        .order("created_at", desc=is_desc)
        .limit(500)
        .execute()
    )
    transactions = resp.data or []
    return jsonify({"document": doc, "transactions": transactions, "count": len(transactions)})


@app.route("/api/transactions", methods=["GET"])
@handle_api_error
def list_transactions() -> Any:
    client = get_supabase()
    query = client.table("document_transactions").select(TRANSACTIONS_SELECT)

    status_after = clean_str(request.args.get("status_after"))
    if status_after:
        if status_after not in VALID_STATUSES:
            raise ValidationError(f"Invalid status_after filter: '{status_after}'.")
        query = query.eq("status_after", status_after)

    office_id = clean_uuid(request.args.get("office_id"), "office_id")
    if office_id:
        query = query.or_(f"from_office_id.eq.{office_id},to_office_id.eq.{office_id}")

    resp = (
        query.order("transaction_date", desc=True)
        .order("created_at", desc=True)
        .limit(2000)
        .execute()
    )
    transactions = resp.data or []

    search = clean_str(request.args.get("search"))
    if search:
        transactions = [
            tx
            for tx in transactions
            if matches_search(
                tx,
                search,
                [
                    "action_type",
                    "status_after",
                    "remarks",
                    "document.reference_no",
                    "document.subject",
                    "from_office.code",
                    "from_office.name",
                    "to_office.code",
                    "to_office.name",
                    "handled_by.full_name",
                ],
            )
        ]

    return jsonify({"transactions": transactions, "count": len(transactions)})


@app.route("/api/transactions/<tx_id>", methods=["DELETE"])
@handle_api_error
def delete_transaction(tx_id: str) -> Any:
    valid_id = require_uuid(tx_id, "transaction_id")
    client = get_supabase()

    resp = client.table("document_transactions").delete().eq("id", valid_id).execute()
    if not resp.data:
        raise NotFoundError("Transaction log entry not found.")

    return jsonify({"message": "Transaction log entry deleted.", "id": valid_id})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = parse_bool(os.getenv("FLASK_DEBUG"), default=True)
    app.run(host="127.0.0.1", port=port, debug=debug)
