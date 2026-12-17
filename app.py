"""
Campus-Based Document Transaction and Monitoring System (EVSU-OC DTMS)
Eastern Visayas State University - Ormoc Campus
Flask REST API Server, Supabase Auth (Dual-Portal), & Supabase Storage Integration
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable

from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from postgrest.exceptions import APIError
from storage3.utils import StorageException
from supabase import Client, ClientOptions, create_client
from supabase_auth.errors import AuthApiError
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "evsu-oc-dtms-dev-secret-key")
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB request cap

# Philippine Standard Time (UTC+8, no DST) avoids Windows tzdata dependency issues
PH_TZ = timezone(timedelta(hours=8))

STORAGE_BUCKET = "document-attachments"
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB per attachment
ALLOWED_ATTACHMENT_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".doc", ".docx"}

VALID_ROLES = ("student", "staff")
VALID_DIRECTIONS = ("Incoming", "Outgoing", "Internal")
VALID_SUBMISSION_SOURCES = ("Student", "Office")

OFFICE_DOCUMENT_TYPES = (
    "Memorandum",
    "Office Order",
    "Letter",
    "Indorsement",
    "Purchase Request",
    "Voucher/Payroll",
    "Report",
    "Other",
)
STUDENT_DOCUMENT_TYPES = (
    "Request Letter",
    "Clearance Form",
    "Excuse Letter",
    "Scholarship Document",
    "Enrollment / Academic Form",
    "Application",
    "Other",
)
VALID_DOCUMENT_TYPES = tuple(dict.fromkeys(OFFICE_DOCUMENT_TYPES + STUDENT_DOCUMENT_TYPES))

VALID_STATUSES = ("Received", "Pending", "Forwarded", "Acknowledged", "Completed", "Returned")
ACTION_NEEDED_STATUSES = ("Received", "Pending", "Forwarded")
STUDENT_IN_PROGRESS_STATUSES = ("Received", "Pending", "Forwarded", "Acknowledged")

DEFAULT_ACTION_BY_STATUS = {
    "Received": "Received at Office",
    "Pending": "Marked Pending for Review",
    "Forwarded": "Forwarded to Office",
    "Acknowledged": "Acknowledged Receipt",
    "Completed": "Completed & Released",
    "Returned": "Returned to Student for Revision",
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
PROFILES_SELECT = (
    "*, "
    "office:offices!fk_profiles_office(id, code, name, category)"
)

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
    "current_office:offices!fk_documents_current_office(id, code, name, category), "
    "submitted_by:profiles!fk_documents_submitted_by_profile(id, full_name, email, student_id_no, program_or_department, year_level, role), "
    "attachments:document_attachments!fk_attachments_document(id, file_name, storage_path, public_url, mime_type, file_size_bytes, uploaded_by_id, created_at)"
)

TRANSACTIONS_SELECT = (
    "*, "
    "document:documents!fk_transactions_document(id, reference_no, subject, document_type, direction, status, submission_source), "
    "from_office:offices!fk_transactions_from_office(id, code, name, category), "
    "to_office:offices!fk_transactions_to_office(id, code, name, category), "
    "handled_by:contacts!fk_transactions_handled_by(id, full_name, designation, office_id, is_staff), "
    "handled_by_profile:profiles!fk_transactions_handled_by_profile(id, full_name, email, designation, role, office_id)"
)

_base_supabase_client: Client | None = None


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


def _read_supabase_config() -> tuple[str, str]:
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
    return url, key


def create_stateless_client(access_token: str | None = None) -> Client:
    """Create a non-persistent Supabase client so concurrent user sessions never collide."""
    url, key = _read_supabase_config()
    headers = {"Authorization": f"Bearer {access_token}"} if access_token else {}
    opts = ClientOptions(
        headers=headers,
        persist_session=False,
        auto_refresh_token=False,
    )
    return create_client(url, key, options=opts)


def _jwt_is_expired(token: str) -> bool:
    """Inspect JWT exp claim locally without network round-trip."""
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return True
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8"))
        exp = payload.get("exp")
        return bool(exp is not None and time.time() >= float(exp) - 30)
    except Exception:
        return True


def _resolve_session_access_token() -> str | None:
    """Return a valid user JWT from Flask session, refreshing if needed."""
    token = session.get("access_token")
    if not token:
        return None
    if not _jwt_is_expired(token):
        return token

    refresh_token = session.get("refresh_token")
    if refresh_token:
        try:
            auth_client = create_stateless_client()
            refreshed = auth_client.auth.refresh_session(refresh_token)
            if refreshed and refreshed.session:
                session["access_token"] = refreshed.session.access_token
                session["refresh_token"] = refreshed.session.refresh_token
                return refreshed.session.access_token
        except Exception:
            pass

    session.pop("access_token", None)
    session.pop("refresh_token", None)
    return None


def get_supabase(use_user_token: bool = True) -> Client:
    """Return a Supabase client scoped to the logged-in user JWT when available."""
    global _base_supabase_client
    if use_user_token:
        try:
            token = _resolve_session_access_token()
            if token:
                return create_stateless_client(access_token=token)
        except RuntimeError:
            # Outside request context (e.g., startup or CLI diagnostics)
            pass

    if _base_supabase_client is None:
        _base_supabase_client = create_stateless_client()
    return _base_supabase_client


def reset_supabase_client() -> None:
    global _base_supabase_client
    _base_supabase_client = None


@app.errorhandler(RequestEntityTooLarge)
def handle_payload_too_large(_err: RequestEntityTooLarge) -> Any:
    return jsonify(
        {
            "error": "Uploaded files exceed the 25 MB maximum request size.",
            "code": "PAYLOAD_TOO_LARGE",
        }
    ), 413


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
        except AuthApiError as exc:
            msg = getattr(exc, "message", None) or str(exc)
            lowered = msg.lower()
            if "already registered" in lowered or "already exists" in lowered:
                return jsonify({"error": "An account with this email is already registered.", "code": "EMAIL_EXISTS"}), 409
            if "email not confirmed" in lowered:
                return (
                    jsonify(
                        {
                            "error": "Email not yet confirmed. Please check your inbox for the verification link "
                            "(or disable 'Confirm email' in Supabase Auth > Providers > Email).",
                            "code": "EMAIL_NOT_CONFIRMED",
                        }
                    ),
                    403,
                )
            if "invalid login credentials" in lowered:
                return jsonify({"error": "Invalid email or password.", "code": "INVALID_CREDENTIALS"}), 401
            status = getattr(exc, "status", 400) or 400
            return jsonify({"error": msg, "code": "AUTH_ERROR"}), int(status) if 400 <= int(status) < 600 else 400
        except StorageException as exc:
            msg = str(exc)
            if "Bucket not found" in msg:
                return (
                    jsonify(
                        {
                            "error": "Storage bucket 'document-attachments' was not found. Please run the updated schema.sql in Supabase SQL Editor.",
                            "code": "STORAGE_BUCKET_MISSING",
                        }
                    ),
                    503,
                )
            return jsonify({"error": f"Supabase Storage error: {msg}", "code": "STORAGE_ERROR"}), 502
        except APIError as exc:
            pg_code = getattr(exc, "code", None) or ""
            msg = getattr(exc, "message", None) or str(exc)
            if pg_code == "PGRST205" or "Could not find the table" in msg or "Could not find the" in msg:
                return (
                    jsonify(
                        {
                            "error": "Database schema is missing or outdated in Supabase. Please run the updated schema.sql in the Supabase SQL Editor.",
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
                            "error": "Referenced office, contact, or user profile record was not found.",
                            "code": "INVALID_REFERENCE",
                            "details": msg,
                        }
                    ),
                    400,
                )
            if pg_code in ("23514", "22P02"):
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


# -----------------------------------------------------------------------------
# AUTHENTICATION & ROLE-BASED DECORATORS
# -----------------------------------------------------------------------------
def get_current_user() -> dict[str, Any] | None:
    user_id = session.get("user_id")
    role = session.get("role")
    if not user_id or role not in VALID_ROLES:
        return None
    return {
        "id": user_id,
        "role": role,
        "full_name": session.get("full_name") or "",
        "email": session.get("email") or "",
        "student_id_no": session.get("student_id_no"),
        "program_or_department": session.get("program_or_department"),
        "year_level": session.get("year_level"),
        "designation": session.get("designation"),
        "office_id": session.get("office_id"),
        "office_code": session.get("office_code"),
        "office_name": session.get("office_name"),
    }


def _populate_session_from_profile(profile: dict[str, Any], auth_session: Any = None) -> dict[str, Any]:
    office = profile.get("office") or {}
    session["user_id"] = profile["id"]
    session["role"] = profile["role"]
    session["full_name"] = profile.get("full_name")
    session["email"] = profile.get("email")
    session["student_id_no"] = profile.get("student_id_no")
    session["program_or_department"] = profile.get("program_or_department")
    session["year_level"] = profile.get("year_level")
    session["designation"] = profile.get("designation")
    session["office_id"] = profile.get("office_id")
    session["office_code"] = office.get("code")
    session["office_name"] = office.get("name")
    if auth_session is not None:
        session["access_token"] = getattr(auth_session, "access_token", None)
        session["refresh_token"] = getattr(auth_session, "refresh_token", None)
    return get_current_user() or {}


def login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not get_current_user():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required. Please log in.", "code": "UNAUTHORIZED"}), 401
            return redirect(url_for("login_page"))
        return fn(*args, **kwargs)

    return wrapper


def role_required(*allowed_roles: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            user = get_current_user()
            if not user:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Authentication required. Please log in.", "code": "UNAUTHORIZED"}), 401
                return redirect(url_for("login_page"))
            if user["role"] not in allowed_roles:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "You do not have permission to access this resource.", "code": "FORBIDDEN"}), 403
                return redirect(url_for("student_portal" if user["role"] == "student" else "staff_portal"))
            return fn(*args, **kwargs)

        return wrapper

    return decorator


# -----------------------------------------------------------------------------
# INPUT VALIDATION & HELPERS
# -----------------------------------------------------------------------------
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


def get_request_payload() -> dict[str, Any]:
    """Support both JSON and multipart/form-data request bodies seamlessly."""
    if request.is_json:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            raise ValidationError("Request body must be a valid JSON object.")
        return data
    if request.form:
        return request.form.to_dict()
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    raise ValidationError("Request body must be JSON or form data.")


def get_json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if data is None or not isinstance(data, dict):
        raise ValidationError("Request body must be a valid JSON object.")
    return data


def generate_reference_no(client: Client, prefix: str = "EVSU-OC") -> str:
    """Generate a unique <PREFIX>-YYYY-MMDD-HHMMSS reference number."""
    base_dt = datetime.now(PH_TZ)
    for offset_sec in range(10):
        candidate = (base_dt + timedelta(seconds=offset_sec)).strftime(f"{prefix}-%Y-%m%d-%H%M%S")
        existing = (
            client.table("documents")
            .select("id")
            .eq("reference_no", candidate)
            .limit(1)
            .execute()
        )
        if not existing.data:
            return candidate
    return f"{base_dt.strftime(f'{prefix}-%Y-%m%d-%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"


def sort_offices(offices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        offices,
        key=lambda o: (OFFICE_SORT_ORDER.get(o.get("code", ""), 50), o.get("name", "")),
    )


def fetch_enriched_profile(client: Client, profile_id: str) -> dict[str, Any] | None:
    resp = client.table("profiles").select(PROFILES_SELECT).eq("id", profile_id).limit(1).execute()
    return resp.data[0] if resp.data else None


def fetch_enriched_document(client: Client, doc_id: str) -> dict[str, Any] | None:
    resp = client.table("documents").select(DOCUMENTS_SELECT).eq("id", doc_id).limit(1).execute()
    if not resp.data:
        return None
    doc = resp.data[0]
    doc["attachments"] = sorted(doc.get("attachments") or [], key=lambda a: a.get("created_at") or "")
    return doc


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


def get_client_ip() -> str | None:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.remote_addr or "")[:64] or None


def record_audit_log(
    client: Client,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    entity_label: str | None = None,
    details: str | None = None,
    actor: dict[str, Any] | None = None,
) -> None:
    """Persist an activity record to audit_logs without interrupting primary workflows."""
    try:
        resolved = actor or get_current_user()
        if not resolved:
            return
        actor_office = resolved.get("office") or {}
        payload = {
            "actor_profile_id": clean_uuid(resolved.get("id"), "actor_profile_id") if resolved.get("id") else None,
            "actor_name": resolved.get("full_name") or resolved.get("email") or "System",
            "actor_role": resolved.get("role"),
            "actor_office_code": resolved.get("office_code") or actor_office.get("code"),
            "action": action,
            "entity_type": entity_type,
            "entity_id": clean_uuid(entity_id, "entity_id") if entity_id else None,
            "entity_label": clean_str(entity_label),
            "details": clean_str(details),
            "ip_address": get_client_ip(),
        }
        client.table("audit_logs").insert(payload).execute()
    except Exception:
        pass


# -----------------------------------------------------------------------------
# SUPABASE STORAGE ATTACHMENT HELPERS
# -----------------------------------------------------------------------------
def prepare_uploaded_files(file_list: list[Any]) -> list[dict[str, Any]]:
    """Validate extensions and 10 MB per-file limits before uploading to Storage."""
    prepared: list[dict[str, Any]] = []
    for storage_file in file_list:
        if not storage_file or not getattr(storage_file, "filename", None):
            continue
        original_name = os.path.basename(storage_file.filename).strip()
        if not original_name:
            continue

        ext = os.path.splitext(original_name)[1].lower()
        if ext not in ALLOWED_ATTACHMENT_EXTENSIONS:
            raise ValidationError(
                f"File '{original_name}' has unsupported extension '{ext or 'none'}'. "
                f"Allowed: {', '.join(sorted(ALLOWED_ATTACHMENT_EXTENSIONS))}."
            )

        file_bytes = storage_file.read()
        if not file_bytes:
            raise ValidationError(f"File '{original_name}' is empty.")
        if len(file_bytes) > MAX_FILE_SIZE_BYTES:
            raise ValidationError(f"File '{original_name}' exceeds the 10 MB maximum file size.")

        safe_name = secure_filename(original_name) or f"attachment{ext}"
        mime_type = (
            getattr(storage_file, "mimetype", None)
            or mimetypes.guess_type(original_name)[0]
            or "application/octet-stream"
        )
        prepared.append(
            {
                "original_name": original_name,
                "safe_name": safe_name,
                "bytes": file_bytes,
                "size": len(file_bytes),
                "mime_type": mime_type,
            }
        )
    return prepared


def upload_prepared_attachments(
    client: Client,
    doc_id: str,
    uploaded_by_id: str | None,
    prepared_files: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Upload validated files to Supabase Storage and record metadata in document_attachments."""
    if not prepared_files:
        return []

    created_records: list[dict[str, Any]] = []
    uploaded_paths: list[str] = []
    stamp = datetime.now(PH_TZ).strftime("%Y%m%d%H%M%S")

    try:
        for item in prepared_files:
            storage_path = f"{doc_id}/{stamp}_{uuid.uuid4().hex[:6]}_{item['safe_name']}"
            client.storage.from_(STORAGE_BUCKET).upload(
                path=storage_path,
                file=item["bytes"],
                file_options={"content-type": item["mime_type"], "upsert": "true"},
            )
            uploaded_paths.append(storage_path)

            public_url = client.storage.from_(STORAGE_BUCKET).get_public_url(storage_path)
            meta_payload = {
                "document_id": doc_id,
                "uploaded_by_id": uploaded_by_id,
                "file_name": item["original_name"],
                "storage_path": storage_path,
                "public_url": public_url,
                "mime_type": item["mime_type"],
                "file_size_bytes": item["size"],
            }
            att_resp = client.table("document_attachments").insert(meta_payload).execute()
            if att_resp.data:
                created_records.append(att_resp.data[0])
    except Exception:
        if uploaded_paths:
            try:
                client.storage.from_(STORAGE_BUCKET).remove(uploaded_paths)
            except Exception:
                pass
        raise

    return created_records


def remove_storage_objects(client: Client, attachments: list[dict[str, Any]]) -> None:
    paths = [a.get("storage_path") for a in attachments if a.get("storage_path")]
    if paths:
        try:
            client.storage.from_(STORAGE_BUCKET).remove(paths)
        except Exception:
            pass


# -----------------------------------------------------------------------------
# PAGE ROUTES (DUAL-PORTAL & UNIFIED LOGIN)
# -----------------------------------------------------------------------------
@app.route("/")
def index() -> Any:
    user = get_current_user()
    if not user:
        return redirect(url_for("login_page"))
    if user["role"] == "student":
        return redirect(url_for("student_portal"))
    return redirect(url_for("staff_portal"))


@app.route("/login")
def login_page() -> Any:
    user = get_current_user()
    if user:
        return redirect(url_for("student_portal" if user["role"] == "student" else "staff_portal"))
    return render_template("login.html")


@app.route("/logout")
def logout_page() -> Any:
    user = get_current_user()
    if user:
        record_audit_log(
            get_base_supabase(),
            "USER_LOGOUT",
            "profile",
            entity_id=user["id"],
            entity_label=user["email"],
            details=f"Signed out of {user['role']} portal.",
            actor=user,
        )
    session.clear()
    return redirect(url_for("login_page"))


@app.route("/student")
@login_required
@role_required("student")
def student_portal() -> str:
    return render_template("student_dashboard.html", current_user=get_current_user())


@app.route("/staff")
@login_required
@role_required("staff")
def staff_portal() -> str:
    return render_template("staff_dashboard.html", current_user=get_current_user())


# -----------------------------------------------------------------------------
# HEALTH & DIAGNOSTICS
# -----------------------------------------------------------------------------
@app.route("/api/health", methods=["GET"])
def health_check() -> Any:
    try:
        client = get_base_supabase() if "_base_supabase_client" in globals() else get_supabase(use_user_token=False)
        resp = client.table("offices").select("id", count="exact").limit(1).execute()
        client.table("profiles").select("id").limit(1).execute()
        client.table("document_attachments").select("id").limit(1).execute()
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
                    "Supabase connected, but upgraded tables (profiles / document_attachments) were not found. "
                    "Run the updated schema.sql in your Supabase SQL Editor."
                    if pg_code == "PGRST205"
                    else msg
                ),
            }
        ), 200
    except Exception as exc:
        return jsonify({"ok": False, "configured": True, "schema_ready": False, "code": "CONNECTION_ERROR", "error": str(exc)}), 200


def get_base_supabase() -> Client:
    return get_supabase(use_user_token=False)


# -----------------------------------------------------------------------------
# SUPABASE AUTH ENDPOINTS (REGISTER, LOGIN, LOGOUT, ME)
# -----------------------------------------------------------------------------
@app.route("/api/auth/register", methods=["POST"])
@handle_api_error
def auth_register() -> Any:
    data = get_json_body()
    role = (clean_str(data.get("role")) or "").lower()
    if role not in VALID_ROLES:
        raise ValidationError("Role must be either 'student' or 'staff'.")

    full_name = clean_str(data.get("full_name"))
    email = (clean_str(data.get("email")) or "").lower()
    password = data.get("password") or ""

    if not full_name:
        raise ValidationError("Full name is required.")
    if not email or "@" not in email:
        raise ValidationError("A valid email address is required.")
    if len(str(password)) < 6:
        raise ValidationError("Password must be at least 6 characters long.")

    student_id_no = clean_str(data.get("student_id_no"))
    program_or_department = clean_str(data.get("program_or_department"))
    year_level = clean_str(data.get("year_level"))
    designation = clean_str(data.get("designation"))
    office_id = clean_uuid(data.get("office_id"), "office_id")

    if role == "student":
        if not student_id_no:
            raise ValidationError("EVSU Student ID Number is required for student registration.")
        if not program_or_department:
            raise ValidationError("Academic Program / Department is required for student registration.")
        designation = None
    else:
        if not office_id:
            raise ValidationError("Assigned EVSU-OC Office is required for office staff registration.")
        if not designation:
            raise ValidationError("Staff designation / position is required.")
        student_id_no = None
        year_level = None

    auth_client = create_stateless_client()
    auth_resp = auth_client.auth.sign_up(
        {
            "email": email,
            "password": str(password),
            "options": {
                "data": {
                    "role": role,
                    "full_name": full_name,
                }
            },
        }
    )

    if not auth_resp or not auth_resp.user:
        raise AppError("Failed to create Supabase Auth user.", status_code=400, code="SIGNUP_FAILED")

    user_id = auth_resp.user.id
    auth_session = auth_resp.session
    db_client = (
        create_stateless_client(access_token=auth_session.access_token)
        if auth_session and getattr(auth_session, "access_token", None)
        else get_base_supabase()
    )

    profile_payload = {
        "id": user_id,
        "role": role,
        "full_name": full_name,
        "email": email,
        "student_id_no": student_id_no,
        "program_or_department": program_or_department,
        "year_level": year_level,
        "designation": designation,
        "office_id": office_id,
    }
    db_client.table("profiles").upsert(profile_payload, on_conflict="id").execute()
    profile = fetch_enriched_profile(db_client, user_id) or profile_payload

    record_audit_log(
        db_client,
        "USER_REGISTERED",
        "profile",
        entity_id=user_id,
        entity_label=email,
        details=f"Registered {role} account ({full_name}).",
        actor=profile,
    )

    if auth_session and getattr(auth_session, "access_token", None):
        session_user = _populate_session_from_profile(profile, auth_session)
        return (
            jsonify(
                {
                    "user": session_user,
                    "logged_in": True,
                    "redirect_url": url_for("student_portal" if role == "student" else "staff_portal"),
                    "message": "Registration successful. Redirecting to your portal...",
                }
            ),
            201,
        )

    return (
        jsonify(
            {
                "user": profile,
                "logged_in": False,
                "requires_email_confirmation": True,
                "message": "Account registered! Please confirm your email address before logging in.",
            }
        ),
        201,
    )


@app.route("/api/auth/login", methods=["POST"])
@handle_api_error
def auth_login() -> Any:
    data = get_json_body()
    email = (clean_str(data.get("email")) or "").lower()
    password = data.get("password") or ""
    expected_role = clean_str(data.get("expected_role"))

    if not email or not password:
        raise ValidationError("Email and password are required.")

    auth_client = create_stateless_client()
    auth_resp = auth_client.auth.sign_in_with_password({"email": email, "password": str(password)})
    if not auth_resp or not auth_resp.user or not auth_resp.session:
        raise AppError("Invalid email or password.", status_code=401, code="INVALID_CREDENTIALS")

    db_client = create_stateless_client(access_token=auth_resp.session.access_token)
    profile = fetch_enriched_profile(db_client, auth_resp.user.id)
    if not profile:
        raise AppError(
            "Your authentication account has no DTMS profile yet. Please register via the Sign Up tab.",
            status_code=404,
            code="PROFILE_NOT_FOUND",
        )

    if expected_role and expected_role in VALID_ROLES and profile["role"] != expected_role:
        actual_label = "Office Staff" if profile["role"] == "staff" else "Student"
        raise AppError(
            f"This account is registered as {actual_label}. Please use the {actual_label} Login tab.",
            status_code=403,
            code="ROLE_MISMATCH",
        )

    session_user = _populate_session_from_profile(profile, auth_resp.session)
    record_audit_log(
        db_client,
        "USER_LOGIN",
        "profile",
        entity_id=profile["id"],
        entity_label=email,
        details=f"Signed into {profile['role']} portal.",
        actor=session_user,
    )
    redirect_url = url_for("student_portal" if profile["role"] == "student" else "staff_portal")
    return jsonify({"user": session_user, "redirect_url": redirect_url, "message": "Login successful."})


@app.route("/api/auth/logout", methods=["POST"])
def auth_logout() -> Any:
    user = get_current_user()
    if user:
        record_audit_log(
            get_base_supabase(),
            "USER_LOGOUT",
            "profile",
            entity_id=user["id"],
            entity_label=user["email"],
            details=f"Signed out of {user['role']} portal.",
            actor=user,
        )
    session.clear()
    return jsonify({"message": "Logged out successfully.", "redirect_url": url_for("login_page")})


@app.route("/api/auth/me", methods=["GET"])
@login_required
@handle_api_error
def auth_me() -> Any:
    user = get_current_user()
    return jsonify({"user": user})


# -----------------------------------------------------------------------------
# OFFICES DIRECTORY (PUBLIC READ FOR REGISTRATION DROPDOWNS & PORTALS)
# -----------------------------------------------------------------------------
@app.route("/api/offices", methods=["GET"])
@handle_api_error
def list_offices() -> Any:
    client = get_base_supabase()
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
# STUDENT PORTAL ENDPOINTS
# -----------------------------------------------------------------------------
@app.route("/api/student/documents", methods=["GET"])
@login_required
@role_required("student")
@handle_api_error
def list_student_documents() -> Any:
    user = get_current_user()
    assert user is not None
    client = get_supabase()

    resp = (
        client.table("documents")
        .select(DOCUMENTS_SELECT)
        .eq("submitted_by_profile_id", user["id"])
        .order("date_received_or_sent", desc=True)
        .order("created_at", desc=True)
        .limit(1000)
        .execute()
    )
    all_docs = resp.data or []
    for doc in all_docs:
        doc["attachments"] = sorted(doc.get("attachments") or [], key=lambda a: a.get("created_at") or "")

    status_counts = {s: 0 for s in VALID_STATUSES}
    for doc in all_docs:
        st = doc.get("status")
        if st in status_counts:
            status_counts[st] += 1

    summary = {
        "total_submitted": len(all_docs),
        "in_progress": sum(status_counts[s] for s in STUDENT_IN_PROGRESS_STATUSES),
        "completed": status_counts["Completed"],
        "returned": status_counts["Returned"],
        "status_counts": status_counts,
    }

    filtered = all_docs
    status_filter = clean_str(request.args.get("status"))
    if status_filter:
        if status_filter == "IN_PROGRESS":
            filtered = [d for d in filtered if d.get("status") in STUDENT_IN_PROGRESS_STATUSES]
        elif status_filter in VALID_STATUSES:
            filtered = [d for d in filtered if d.get("status") == status_filter]
        else:
            raise ValidationError(f"Invalid status filter: '{status_filter}'.")

    search = clean_str(request.args.get("search"))
    if search:
        filtered = [
            d
            for d in filtered
            if matches_search(
                d,
                search,
                [
                    "reference_no",
                    "subject",
                    "description",
                    "document_type",
                    "status",
                    "originating_office.code",
                    "originating_office.name",
                    "current_office.code",
                    "current_office.name",
                ],
            )
        ]

    return jsonify({"documents": filtered, "count": len(filtered), "summary": summary})


@app.route("/api/student/documents", methods=["POST"])
@login_required
@role_required("student")
@handle_api_error
def create_student_document() -> Any:
    user = get_current_user()
    assert user is not None
    data = get_request_payload()
    client = get_supabase()

    subject = clean_str(data.get("subject"))
    if not subject:
        raise ValidationError("Document subject / title is required.")

    target_office_id = clean_uuid(
        data.get("target_office_id") or data.get("current_office_id"),
        "target_office_id",
    )
    if not target_office_id:
        raise ValidationError("Please select the target EVSU-OC receiving office.")

    document_type = clean_str(data.get("document_type")) or "Request Letter"
    if document_type not in VALID_DOCUMENT_TYPES:
        raise ValidationError(f"Invalid document type: '{document_type}'.")

    description = clean_str(data.get("description"))
    files = request.files.getlist("attachments") if request.files else []
    prepared_files = prepare_uploaded_files(files)

    reference_no = generate_reference_no(client, prefix="EVSU-STU")
    now_iso = datetime.now(PH_TZ).isoformat()

    doc_payload = {
        "reference_no": reference_no,
        "direction": "Incoming",
        "document_type": document_type,
        "subject": subject,
        "description": description,
        "originating_office_id": target_office_id,
        "current_office_id": target_office_id,
        "submitted_by_profile_id": user["id"],
        "submission_source": "Student",
        "status": "Pending",
        "date_received_or_sent": now_iso,
    }

    doc_resp = client.table("documents").insert(doc_payload).execute()
    if not doc_resp.data:
        raise AppError("Failed to submit document.", status_code=500, code="INSERT_FAILED")

    new_doc_id = doc_resp.data[0]["id"]
    uploaded_attachments: list[dict[str, Any]] = []

    try:
        uploaded_attachments = upload_prepared_attachments(client, new_doc_id, user["id"], prepared_files)
        student_tag = f" ({user['student_id_no']})" if user.get("student_id_no") else ""
        initial_remarks = (
            description
            or f"Submitted via Student Portal by {user['full_name']}{student_tag}."
        )
        tx_payload = {
            "document_id": new_doc_id,
            "action_type": "Submitted by Student",
            "from_office_id": None,
            "to_office_id": target_office_id,
            "status_after": "Pending",
            "handled_by_profile_id": user["id"],
            "transaction_date": now_iso,
            "remarks": initial_remarks,
        }
        tx_resp = client.table("document_transactions").insert(tx_payload).execute()
    except Exception:
        remove_storage_objects(client, uploaded_attachments)
        client.table("documents").delete().eq("id", new_doc_id).execute()
        raise

    enriched_doc = fetch_enriched_document(client, new_doc_id) or doc_resp.data[0]
    enriched_tx = (
        fetch_enriched_transaction(client, tx_resp.data[0]["id"])
        if tx_resp.data
        else None
    )

    record_audit_log(
        client,
        "STUDENT_SUBMITTED_DOCUMENT",
        "document",
        entity_id=new_doc_id,
        entity_label=reference_no,
        details=f"Submitted '{subject}' ({document_type}) with {len(uploaded_attachments)} attachment(s).",
    )

    return (
        jsonify(
            {
                "document": enriched_doc,
                "transaction": enriched_tx,
                "attachments": enriched_doc.get("attachments", uploaded_attachments),
                "message": "Document submitted successfully!",
            }
        ),
        201,
    )


@app.route("/api/student/documents/<doc_id>/transactions", methods=["GET"])
@login_required
@role_required("student")
@handle_api_error
def get_student_document_transactions(doc_id: str) -> Any:
    return get_document_transactions(doc_id)


# -----------------------------------------------------------------------------
# SHARED ATTACHMENT ENDPOINTS (STAFF OR OWNING STUDENT)
# -----------------------------------------------------------------------------
@app.route("/api/documents/<doc_id>/attachments", methods=["POST"])
@login_required
@handle_api_error
def upload_document_attachments(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    user = get_current_user()
    assert user is not None
    client = get_supabase()

    doc = fetch_enriched_document(client, valid_id)
    if not doc:
        raise NotFoundError("Document not found.")

    if user["role"] == "student" and doc.get("submitted_by_profile_id") != user["id"]:
        raise AppError("You can only upload attachments to your own submissions.", status_code=403, code="FORBIDDEN")

    files = request.files.getlist("attachments") or request.files.getlist("file")
    prepared = prepare_uploaded_files(files)
    if not prepared:
        raise ValidationError("Please select at least one valid file to upload.")

    created = upload_prepared_attachments(client, valid_id, user["id"], prepared)
    enriched_doc = fetch_enriched_document(client, valid_id)
    record_audit_log(
        client,
        "ATTACHMENT_UPLOADED",
        "attachment",
        entity_id=valid_id,
        entity_label=doc.get("reference_no"),
        details=f"Uploaded {len(created)} attachment(s): {', '.join(a.get('file_name', '') for a in created)}.",
    )
    return (
        jsonify(
            {
                "attachments": created,
                "document": enriched_doc,
                "message": f"Uploaded {len(created)} attachment(s).",
            }
        ),
        201,
    )


@app.route("/api/documents/<doc_id>/attachments/<att_id>", methods=["DELETE"])
@login_required
@handle_api_error
def delete_document_attachment(doc_id: str, att_id: str) -> Any:
    valid_doc_id = require_uuid(doc_id, "document_id")
    valid_att_id = require_uuid(att_id, "attachment_id")
    user = get_current_user()
    assert user is not None
    client = get_supabase()

    doc = fetch_enriched_document(client, valid_doc_id)
    if not doc:
        raise NotFoundError("Document not found.")
    if user["role"] == "student" and doc.get("submitted_by_profile_id") != user["id"]:
        raise AppError("You can only delete attachments on your own submissions.", status_code=403, code="FORBIDDEN")

    resp = (
        client.table("document_attachments")
        .delete()
        .eq("id", valid_att_id)
        .eq("document_id", valid_doc_id)
        .execute()
    )
    if not resp.data:
        raise NotFoundError("Attachment not found.")

    remove_storage_objects(client, resp.data)
    record_audit_log(
        client,
        "ATTACHMENT_DELETED",
        "attachment",
        entity_id=valid_doc_id,
        entity_label=doc.get("reference_no"),
        details=f"Deleted attachment '{resp.data[0].get('file_name')}'.",
    )
    return jsonify({"message": "Attachment deleted.", "id": valid_att_id})


# -----------------------------------------------------------------------------
# STAFF DASHBOARD KPI SUMMARY
# -----------------------------------------------------------------------------
@app.route("/api/dashboard", methods=["GET"])
@login_required
@role_required("staff")
@handle_api_error
def get_dashboard() -> Any:
    user = get_current_user()
    assert user is not None
    client = get_supabase()

    docs_resp = (
        client.table("documents")
        .select("id, status, direction, submission_source, current_office_id, updated_at")
        .limit(5000)
        .execute()
    )
    all_docs = docs_resp.data or []

    my_office_only = parse_bool(request.args.get("my_office"), default=False)
    filter_office_id = clean_uuid(request.args.get("office_id"), "office_id")
    if my_office_only and user.get("office_id"):
        filter_office_id = user["office_id"]

    filter_source = clean_str(request.args.get("submission_source"))

    scoped_docs = all_docs
    if filter_office_id:
        scoped_docs = [d for d in scoped_docs if d.get("current_office_id") == filter_office_id]
    if filter_source in VALID_SUBMISSION_SOURCES:
        scoped_docs = [d for d in scoped_docs if (d.get("submission_source") or "Office") == filter_source]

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
    student_submissions_count = 0

    for doc in scoped_docs:
        st = doc.get("status")
        if st in status_counts:
            status_counts[st] += 1
        direction = doc.get("direction")
        if direction in direction_counts:
            direction_counts[direction] += 1
        if (doc.get("submission_source") or "Office") == "Student":
            student_submissions_count += 1

    my_office_total = 0
    my_office_action_needed = 0
    for doc in all_docs:
        oid = doc.get("current_office_id")
        st = doc.get("status")
        if oid:
            office_total_map[oid] = office_total_map.get(oid, 0) + 1
            if st in ACTION_NEEDED_STATUSES:
                office_active_map[oid] = office_active_map.get(oid, 0) + 1
        if user.get("office_id") and oid == user["office_id"]:
            my_office_total += 1
            if st in ACTION_NEEDED_STATUSES:
                my_office_action_needed += 1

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
            "total_documents": len(scoped_docs),
            "campus_total_documents": len(all_docs),
            "action_needed": action_needed,
            "student_submissions_count": student_submissions_count,
            "my_office_total": my_office_total,
            "my_office_action_needed": my_office_action_needed,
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
# CONTACTS & STAFF DIRECTORY (STAFF CRUD)
# -----------------------------------------------------------------------------
@app.route("/api/contacts", methods=["GET"])
@login_required
@role_required("staff")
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
@login_required
@role_required("staff")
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
    record_audit_log(
        client,
        "CONTACT_CREATED",
        "contact",
        entity_id=enriched.get("id"),
        entity_label=full_name,
        details=f"Added {'staff' if is_staff else 'external'} contact to directory.",
    )
    return jsonify({"contact": enriched, "message": "Contact added successfully."}), 201


@app.route("/api/contacts/<contact_id>", methods=["PUT"])
@login_required
@role_required("staff")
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
    record_audit_log(
        client,
        "CONTACT_UPDATED",
        "contact",
        entity_id=valid_id,
        entity_label=(enriched or existing).get("full_name"),
        details=f"Updated directory fields: {', '.join(update_fields.keys())}.",
    )
    return jsonify({"contact": enriched, "message": "Contact updated successfully."})


@app.route("/api/contacts/<contact_id>", methods=["DELETE"])
@login_required
@role_required("staff")
@handle_api_error
def delete_contact(contact_id: str) -> Any:
    valid_id = require_uuid(contact_id, "contact_id")
    client = get_supabase()

    resp = client.table("contacts").delete().eq("id", valid_id).execute()
    if not resp.data:
        raise NotFoundError("Contact record not found.")

    record_audit_log(
        client,
        "CONTACT_DELETED",
        "contact",
        entity_id=valid_id,
        entity_label=resp.data[0].get("full_name"),
        details="Deleted contact from EVSU-OC directory.",
    )
    return jsonify({"message": "Contact deleted successfully.", "id": valid_id})


# -----------------------------------------------------------------------------
# STAFF DOCUMENTS REGISTRY & MONITORING (CRUD + ATTACHMENTS + FILTERS)
# -----------------------------------------------------------------------------
@app.route("/api/documents", methods=["GET"])
@login_required
@role_required("staff")
@handle_api_error
def list_documents() -> Any:
    user = get_current_user()
    assert user is not None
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

    submission_source = clean_str(request.args.get("submission_source"))
    if submission_source:
        if submission_source not in VALID_SUBMISSION_SOURCES:
            raise ValidationError(f"Invalid submission_source filter: '{submission_source}'.")
        query = query.eq("submission_source", submission_source)

    my_office = parse_bool(request.args.get("my_office"), default=False)
    office_id = clean_uuid(request.args.get("office_id"), "office_id")
    if my_office and user.get("office_id"):
        office_id = user["office_id"]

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
    for doc in documents:
        doc["attachments"] = sorted(doc.get("attachments") or [], key=lambda a: a.get("created_at") or "")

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
                    "submission_source",
                    "sender.full_name",
                    "sender.external_organization",
                    "submitted_by.full_name",
                    "submitted_by.student_id_no",
                    "submitted_by.program_or_department",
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
@login_required
@handle_api_error
def get_document(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    user = get_current_user()
    assert user is not None
    client = get_supabase()
    doc = fetch_enriched_document(client, valid_id)
    if not doc:
        raise NotFoundError("Document not found.")
    if user["role"] == "student" and doc.get("submitted_by_profile_id") != user["id"]:
        raise AppError("You do not have permission to view this document.", status_code=403, code="FORBIDDEN")
    return jsonify({"document": doc})


@app.route("/api/documents", methods=["POST"])
@login_required
@role_required("staff")
@handle_api_error
def create_document() -> Any:
    user = get_current_user()
    assert user is not None
    data = get_request_payload()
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

    files = request.files.getlist("attachments") if request.files else []
    prepared_files = prepare_uploaded_files(files)

    reference_no = clean_str(data.get("reference_no")) or generate_reference_no(client)
    description = clean_str(data.get("description"))

    sender_id = clean_uuid(data.get("sender_id"), "sender_id")
    recipient_id = clean_uuid(data.get("recipient_id"), "recipient_id")
    originating_office_id = clean_uuid(data.get("originating_office_id"), "originating_office_id")
    current_office_id = (
        clean_uuid(data.get("current_office_id"), "current_office_id")
        or originating_office_id
        or user.get("office_id")
    )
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
        "submission_source": "Office",
        "status": status,
        "date_received_or_sent": date_received_or_sent,
    }

    doc_resp = client.table("documents").insert(doc_payload).execute()
    if not doc_resp.data:
        raise AppError("Failed to register document.", status_code=500, code="INSERT_FAILED")

    new_doc_id = doc_resp.data[0]["id"]
    uploaded_attachments: list[dict[str, Any]] = []

    try:
        uploaded_attachments = upload_prepared_attachments(client, new_doc_id, user["id"], prepared_files)
        initial_action = clean_str(data.get("initial_action_type")) or "Document Registered"
        initial_remarks = (
            clean_str(data.get("initial_remarks"))
            or f"Initial {direction.lower()} {document_type.lower()} registration logged by {user['full_name']}."
        )
        tx_payload = {
            "document_id": new_doc_id,
            "action_type": initial_action,
            "from_office_id": originating_office_id,
            "to_office_id": current_office_id,
            "status_after": status,
            "handled_by_id": handled_by_id or assigned_personnel_id or recipient_id,
            "handled_by_profile_id": user["id"],
            "transaction_date": date_received_or_sent,
            "remarks": initial_remarks,
        }
        tx_resp = client.table("document_transactions").insert(tx_payload).execute()
    except Exception:
        remove_storage_objects(client, uploaded_attachments)
        client.table("documents").delete().eq("id", new_doc_id).execute()
        raise

    enriched_doc = fetch_enriched_document(client, new_doc_id) or doc_resp.data[0]
    enriched_tx = (
        fetch_enriched_transaction(client, tx_resp.data[0]["id"])
        if tx_resp.data
        else None
    )

    record_audit_log(
        client,
        "DOCUMENT_REGISTERED",
        "document",
        entity_id=new_doc_id,
        entity_label=reference_no,
        details=f"Registered {direction} {document_type}: '{subject}' ({len(uploaded_attachments)} attachment(s)).",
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
@login_required
@role_required("staff")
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
    changed_cols = [k for k in update_fields if k != "updated_at"]
    record_audit_log(
        client,
        "DOCUMENT_UPDATED",
        "document",
        entity_id=valid_id,
        entity_label=(enriched_doc or existing).get("reference_no"),
        details=f"Edited document fields: {', '.join(changed_cols)}.",
    )
    return jsonify({"document": enriched_doc, "message": "Document updated successfully."})


@app.route("/api/documents/<doc_id>", methods=["DELETE"])
@login_required
@role_required("staff")
@handle_api_error
def delete_document(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    client = get_supabase()

    existing = fetch_enriched_document(client, valid_id)
    if not existing:
        raise NotFoundError("Document not found.")

    remove_storage_objects(client, existing.get("attachments") or [])
    resp = client.table("documents").delete().eq("id", valid_id).execute()
    if not resp.data:
        raise NotFoundError("Document not found.")

    record_audit_log(
        client,
        "DOCUMENT_DELETED",
        "document",
        entity_id=valid_id,
        entity_label=existing.get("reference_no"),
        details=f"Deleted document '{existing.get('subject')}' and its attachments/history.",
    )
    return jsonify({"message": "Document, attachments, and transaction history deleted.", "id": valid_id})


# -----------------------------------------------------------------------------
# DOCUMENT ROUTING, RECEIVING & RELEASE CONFIRMATION (AUTO-TAGS STAFF PROFILE)
# -----------------------------------------------------------------------------
@app.route("/api/documents/<doc_id>/route", methods=["POST"])
@login_required
@role_required("staff")
@handle_api_error
def route_document(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    user = get_current_user()
    assert user is not None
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
        "handled_by_profile_id": user["id"],
        "transaction_date": transaction_date,
        "remarks": remarks,
    }

    try:
        tx_resp = client.table("document_transactions").insert(tx_payload).execute()
    except Exception:
        client.table("documents").update(prev_doc_state).eq("id", valid_id).execute()
        raise

    enriched_doc = fetch_enriched_document(client, valid_id)
    enriched_tx = (
        fetch_enriched_transaction(client, tx_resp.data[0]["id"])
        if tx_resp.data
        else None
    )

    record_audit_log(
        client,
        "DOCUMENT_ROUTED",
        "document",
        entity_id=valid_id,
        entity_label=existing.get("reference_no"),
        details=f"{action_type} -> status '{status_after}'." + (f" Remarks: {remarks}" if remarks else ""),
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
@login_required
@handle_api_error
def get_document_transactions(doc_id: str) -> Any:
    valid_id = require_uuid(doc_id, "document_id")
    user = get_current_user()
    assert user is not None
    client = get_supabase()

    doc = fetch_enriched_document(client, valid_id)
    if not doc:
        raise NotFoundError("Document not found.")

    if user["role"] == "student" and doc.get("submitted_by_profile_id") != user["id"]:
        raise AppError("You can only view the timeline of your own submissions.", status_code=403, code="FORBIDDEN")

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
@login_required
@role_required("staff")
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
                    "handled_by_profile.full_name",
                ],
            )
        ]

    return jsonify({"transactions": transactions, "count": len(transactions)})


@app.route("/api/transactions/<tx_id>", methods=["DELETE"])
@login_required
@role_required("staff")
@handle_api_error
def delete_transaction(tx_id: str) -> Any:
    valid_id = require_uuid(tx_id, "transaction_id")
    client = get_supabase()

    resp = client.table("document_transactions").delete().eq("id", valid_id).execute()
    if not resp.data:
        raise NotFoundError("Transaction log entry not found.")

    record_audit_log(
        client,
        "TRANSACTION_DELETED",
        "transaction",
        entity_id=valid_id,
        entity_label=resp.data[0].get("action_type"),
        details="Deleted transaction entry from audit history.",
    )
    return jsonify({"message": "Transaction log entry deleted.", "id": valid_id})


# -----------------------------------------------------------------------------
# STAFF SYSTEM AUDIT TRAIL
# -----------------------------------------------------------------------------
@app.route("/api/audit-logs", methods=["GET"])
@login_required
@role_required("staff")
@handle_api_error
def list_audit_logs() -> Any:
    client = get_supabase()
    try:
        query = client.table("audit_logs").select("*")

        action_filter = clean_str(request.args.get("action"))
        if action_filter:
            query = query.eq("action", action_filter)

        actor_role = clean_str(request.args.get("actor_role"))
        if actor_role:
            query = query.eq("actor_role", actor_role)

        entity_type = clean_str(request.args.get("entity_type"))
        if entity_type:
            query = query.eq("entity_type", entity_type)

        resp = query.order("created_at", desc=True).limit(1000).execute()
        logs = resp.data or []
    except APIError as exc:
        pg_code = getattr(exc, "code", None) or ""
        msg = getattr(exc, "message", None) or str(exc)
        if pg_code == "PGRST205" or "Could not find the table" in msg:
            return jsonify({"logs": [], "count": 0, "audit_ready": False})
        raise

    search = clean_str(request.args.get("search"))
    if search:
        logs = [
            entry
            for entry in logs
            if matches_search(
                entry,
                search,
                ["actor_name", "actor_role", "actor_office_code", "action", "entity_type", "entity_label", "details", "ip_address"],
            )
        ]

    return jsonify({"logs": logs, "count": len(logs), "audit_ready": True})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = parse_bool(os.getenv("FLASK_DEBUG"), default=True)
    app.run(host="127.0.0.1", port=port, debug=debug)
