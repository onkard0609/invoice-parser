import hashlib
import io
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.contrib.auth.hashers import make_password, check_password
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import render, redirect

BASE_DIR = Path(settings.BASE_DIR)
BASE_INCOMING = BASE_DIR / "incoming_invoices"
PROCESSED_DIR = BASE_DIR / "processed"
SKIPPED_DIR = BASE_DIR / "skipped"
FAILED_DIR = BASE_DIR / "failed"
NEEDS_PW_DIR = BASE_DIR / "needs_password"
OUTPUT_DIR = BASE_DIR / "output"
DB_PATH = BASE_DIR / "db.sqlite3"

# Legacy watcher subdirectories (for backward-compatible backfill & hash scanning)
LEGACY_PROCESSED_DIR = BASE_INCOMING / "processed"
LEGACY_SKIPPED_DIR = BASE_INCOMING / "skipped"
LEGACY_FAILED_DIR = BASE_INCOMING / "failed"
LEGACY_NEEDS_PW_DIR = BASE_INCOMING / "needs_password"

for _d in (BASE_INCOMING, PROCESSED_DIR, SKIPPED_DIR, FAILED_DIR, NEEDS_PW_DIR):
    _d.mkdir(parents=True, exist_ok=True)

VALID_ROLES = ("super_user", "admin", "company_admin", "user")

DEFAULT_USERS = [
    ("superadmin", "super123", "super_user", "KAN"),
    ("admin", "admin123", "admin", "KAN"),
    ("comp_a_admin", "comp123", "company_admin", "Company_A"),
    ("user", "user123", "user", "Company_A"),
    ("user1", "pass123", "user", "Company_A"),
    ("user2", "pass123", "user", "Company_B"),
    ("user3", "pass123", "user", "Company_C"),
]

DEFAULT_COMPANIES = [
    ("KAN", "KAN Infotech (Platform Owner)", "Active", "Enterprise"),
    ("Company_A", "Company A", "Active", "Pro"),
    ("Company_B", "Company B", "Active", "Standard"),
    ("Company_C", "Company C", "Pending", "Standard"),
]


def _get_conn():
    return sqlite3.connect(str(DB_PATH), timeout=30.0)


def _sha256_path(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _init_users_db():
    conn = _get_conn()
    try:
        cur = conn.cursor()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS portal_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                company_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id TEXT UNIQUE NOT NULL,
                display_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Active',
                plan TEXT NOT NULL DEFAULT 'Standard',
                created_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor TEXT NOT NULL,
                role TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id TEXT NOT NULL,
                submitted_by TEXT NOT NULL,
                subject TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Open',
                created_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS platform_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                app_name TEXT NOT NULL DEFAULT 'InvoiceAI',
                allow_registrations TEXT NOT NULL DEFAULT 'Yes',
                updated_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS upload_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id TEXT NOT NULL,
                username TEXT NOT NULL,
                saved_filename TEXT UNIQUE NOT NULL,
                orig_filename TEXT NOT NULL,
                file_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                processed_at TEXT DEFAULT ''
            )
            """
        )
        # Global authoritative duplicate index across ALL companies, users, and roles
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS global_invoice_hashes (
                file_hash TEXT PRIMARY KEY,
                first_filename TEXT NOT NULL,
                source_company TEXT DEFAULT '',
                source_user TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Uploaded',
                created_at TEXT NOT NULL
            )
            """
        )

        # Safe migrations
        for sql in (
            "ALTER TABLE portal_users ADD COLUMN email TEXT DEFAULT ''",
            "ALTER TABLE portal_users ADD COLUMN is_active INTEGER DEFAULT 1",
            "ALTER TABLE companies ADD COLUMN verified_domain TEXT DEFAULT ''",
            "ALTER TABLE companies ADD COLUMN notify_email TEXT DEFAULT ''",
            "ALTER TABLE upload_attempts ADD COLUMN processed_at TEXT DEFAULT ''",
            "ALTER TABLE upload_attempts ADD COLUMN failure_reason TEXT DEFAULT ''",
        ):
            try:
                cur.execute(sql)
            except sqlite3.OperationalError:
                pass

        cur.execute("SELECT 1 FROM platform_settings WHERE id = 1")
        if not cur.fetchone():
            cur.execute(
                "INSERT INTO platform_settings (id, app_name, allow_registrations, updated_at) VALUES (1, 'InvoiceAI', 'Yes', ?)",
                (now_str,),
            )

        # Seed default users ONLY when portal_users is completely empty
        cur.execute("SELECT COUNT(*) FROM portal_users")
        if cur.fetchone()[0] == 0:
            for username, raw_pw, role, company_id in DEFAULT_USERS:
                cur.execute(
                    "INSERT INTO portal_users (username, password_hash, role, company_id, created_at) VALUES (?, ?, ?, ?, ?)",
                    (username, make_password(raw_pw), role, company_id, now_str),
                )

        # Seed default companies ONLY when companies table is completely empty
        cur.execute("SELECT COUNT(*) FROM companies")
        if cur.fetchone()[0] == 0:
            for cid, dname, status, plan in DEFAULT_COMPANIES:
                cur.execute(
                    "INSERT INTO companies (company_id, display_name, status, plan, created_at) VALUES (?, ?, ?, ?, ?)",
                    (cid, dname, status, plan, now_str),
                )

        conn.commit()
    finally:
        conn.close()


def _backfill_global_hashes_and_attempts():
    """
    Safely index all previously extracted invoices from BOTH current and legacy folders
    into global_invoice_hashes and upload_attempts without deleting or overwriting records.
    """
    folder_map = [
        (PROCESSED_DIR, "Uploaded"),
        (LEGACY_PROCESSED_DIR, "Uploaded"),
        (SKIPPED_DIR, "Duplicate"),
        (LEGACY_SKIPPED_DIR, "Duplicate"),
        (FAILED_DIR, "Failed"),
        (LEGACY_FAILED_DIR, "Failed"),
        (NEEDS_PW_DIR, "Failed"),
        (LEGACY_NEEDS_PW_DIR, "Failed"),
        (BASE_INCOMING, "Remaining"),
    ]
    conn = _get_conn()
    try:
        cur = conn.cursor()
        # Promote any existing 'Uploaded' rows from upload_attempts into global_invoice_hashes
        cur.execute(
            """
            INSERT OR IGNORE INTO global_invoice_hashes (file_hash, first_filename, source_company, source_user, status, created_at)
            SELECT file_hash, saved_filename, company_id, username, 'Uploaded', created_at
            FROM upload_attempts
            WHERE status = 'Uploaded' AND file_hash != ''
            """
        )

        for folder, status_label in folder_map:
            if not folder.exists():
                continue
            for p in folder.iterdir():
                if not p.is_file():
                    continue
                try:
                    fhash = _sha256_path(p)
                except OSError:
                    continue
                mtime = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                comp = _extract_company_from_filename(p.name)
                usr = _extract_user_from_filename(p.name)

                # Any file in processed/ (even non-PORTAL_ legacy/email files) is globally extracted
                if status_label == "Uploaded" and fhash:
                    cur.execute(
                        """
                        INSERT OR IGNORE INTO global_invoice_hashes
                            (file_hash, first_filename, source_company, source_user, status, created_at)
                        VALUES (?, ?, ?, ?, 'Uploaded', ?)
                        """,
                        (fhash, p.name, comp, usr, mtime),
                    )

                if p.name.startswith("PORTAL_"):
                    cur.execute("SELECT 1 FROM upload_attempts WHERE saved_filename = ?", (p.name,))
                    if not cur.fetchone():
                        processed_at = mtime if status_label in ("Uploaded", "Failed", "Duplicate") else ""
                        cur.execute(
                            """
                            INSERT OR IGNORE INTO upload_attempts
                                (company_id, username, saved_filename, orig_filename, file_hash, status, created_at, processed_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                comp,
                                usr,
                                p.name,
                                _strip_portal_prefix(p.name),
                                fhash,
                                status_label,
                                mtime,
                                processed_at,
                            ),
                        )
        conn.commit()
    finally:
        conn.close()


def _log_audit(actor: str, role: str, action: str, target: str, details: str = ""):
    try:
        conn = _get_conn()
        cur = conn.cursor()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur.execute(
            "INSERT INTO audit_logs (actor, role, action, target, details, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (actor, role, action, target, details, now_str),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def _get_user(username: str):
    _init_users_db()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT username, password_hash, role, company_id, COALESCE(is_active, 1) FROM portal_users WHERE username = ?",
            (username,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "username": row[0],
            "password_hash": row[1],
            "role": row[2],
            "company_id": row[3],
            "is_active": bool(row[4]),
        }
    finally:
        conn.close()


def _list_all_users():
    _init_users_db()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT username, role, company_id, created_at FROM portal_users ORDER BY company_id, role, username")
        return [{"username": r[0], "role": r[1], "company_id": r[2], "created_at": r[3]} for r in cur.fetchall()]
    finally:
        conn.close()


def _list_companies():
    _init_users_db()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT company_id, display_name, status, plan, created_at FROM companies ORDER BY company_id")
        return [{"company_id": r[0], "display_name": r[1], "status": r[2], "plan": r[3], "created_at": r[4]} for r in cur.fetchall()]
    finally:
        conn.close()


def _list_audit_logs(limit=40):
    _init_users_db()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT actor, role, action, target, details, created_at FROM audit_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [{"actor": r[0], "role": r[1], "action": r[2], "target": r[3], "details": r[4], "created_at": r[5]} for r in cur.fetchall()]
    finally:
        conn.close()


def _list_tickets(limit=25):
    _init_users_db()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, company_id, submitted_by, subject, status, created_at FROM support_tickets ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [{"id": r[0], "company_id": r[1], "submitted_by": r[2], "subject": r[3], "status": r[4], "created_at": r[5]} for r in cur.fetchall()]
    finally:
        conn.close()


def _get_settings():
    _init_users_db()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute("SELECT app_name, allow_registrations, updated_at FROM platform_settings WHERE id = 1")
        row = cur.fetchone()
        if not row:
            return {"app_name": "InvoiceAI", "allow_registrations": "Yes", "updated_at": ""}
        return {"app_name": row[0], "allow_registrations": row[1], "updated_at": row[2]}
    finally:
        conn.close()


def _role_home(role: str) -> str:
    if role == "super_user":
        return "super_dashboard"
    if role == "admin":
        return "admin_dashboard"
    if role == "company_admin":
        return "company_dashboard"
    return "customer_portal"


def _get_saved_db_records():
    if not DB_PATH.exists():
        return []
    records = []
    try:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='exported_invoices'")
        if cur.fetchone():
            cur.execute("SELECT * FROM exported_invoices")
            for row in cur.fetchall():
                fname = str(row[1]).strip() if len(row) > 1 and row[1] else ""
                updated = str(row[-1]).strip() if len(row) > 2 and row[-1] else ""
                if fname:
                    records.append((fname, updated))
        conn.close()
    except Exception:
        pass
    return records


def _strip_portal_prefix(filename: str) -> str:
    name = re.sub(r"^PORTAL_[^_]+_[^_]+_\d{8}_\d{6}(?:_\d+)?_", "", filename)
    name = re.sub(r"^PORTAL_[^_]+_\d{8}_\d{6}(?:_\d+)?_", "", name)
    return name


def _extract_company_from_filename(filename: str) -> str:
    if not filename.startswith("PORTAL_"):
        return "Direct / Manual"
    m = re.match(r"^PORTAL_(Company_[^_]+|KAN)_", filename)
    if m:
        return m.group(1)
    if filename.startswith(("PORTAL_user_", "PORTAL_user1_")):
        return "Company_A"
    if filename.startswith("PORTAL_user2_"):
        return "Company_B"
    if filename.startswith("PORTAL_user3_"):
        return "Company_C"
    return "Legacy / Unassigned"


def _extract_user_from_filename(filename: str) -> str:
    if not filename.startswith("PORTAL_"):
        return "direct"
    m = re.match(r"^PORTAL_(?:Company_[^_]+|KAN)_(.+?)_\d{8}_\d{6}(?:_\d+)?_", filename)
    if m:
        return m.group(1)
    m2 = re.match(r"^PORTAL_(.+?)_\d{8}_\d{6}(?:_\d+)?_", filename)
    if m2:
        return m2.group(1)
    return "unknown"


def _file_belongs_to_scope(filename: str, username: str, role: str, company_id: str) -> bool:
    if not filename.startswith("PORTAL_"):
        return role in ("super_user", "admin")
    if role in ("super_user", "admin"):
        return True
    if role == "company_admin":
        if filename.startswith(f"PORTAL_{company_id}_"):
            return True
        if company_id == "Company_A" and filename.startswith(("PORTAL_user_", "PORTAL_user1_")):
            return True
        return False
    if filename.startswith(f"PORTAL_{company_id}_{username}_"):
        return True
    if filename.startswith(f"PORTAL_{username}_"):
        return True
    return False


def _save_uploaded_files_with_dup_check(files, username: str, company_id: str):
    """
    Global content-based (SHA-256) duplicate detection across ALL users, companies, and roles.
    - Failed invoices are NOT treated as duplicates, so retries are allowed.
    - Uploaded or in-progress (Remaining) invoices across ANY company trigger immediate Duplicate.
    - Uses BEGIN IMMEDIATE to prevent concurrent uploads of the same file from bypassing detection.
    """
    _init_users_db()
    _backfill_global_hashes_and_attempts()

    prepared = []
    for f in files:
        if hasattr(f, "seek"):
            f.seek(0)
        raw_bytes = f.read()
        file_hash = hashlib.sha256(raw_bytes).hexdigest()
        orig_name = Path(f.name).name
        prepared.append((orig_name, raw_bytes, file_hash))

    uploaded_count = 0
    duplicate_count = 0
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = _get_conn()
    try:
        conn.isolation_level = None
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE")

        # 1. All globally extracted invoice hashes (all companies, all roles, legacy + new)
        cur.execute("SELECT file_hash FROM global_invoice_hashes WHERE file_hash != ''")
        global_hashes = {r[0] for r in cur.fetchall() if r[0]}

        # 2. All currently in-progress ('Remaining') or already 'Uploaded' attempts globally
        cur.execute(
            "SELECT file_hash FROM upload_attempts WHERE status IN ('Uploaded', 'Remaining') AND file_hash != ''"
        )
        global_hashes |= {r[0] for r in cur.fetchall() if r[0]}

        for orig_name, raw_bytes, file_hash in prepared:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:18]
            safe_name = f"PORTAL_{company_id}_{username}_{timestamp}_{orig_name}"

            if file_hash in global_hashes:
                status = "Duplicate"
                save_path = SKIPPED_DIR / safe_name
                processed_at = now_str
                duplicate_count += 1
            else:
                status = "Remaining"
                save_path = BASE_INCOMING / safe_name
                processed_at = ""
                uploaded_count += 1
                global_hashes.add(file_hash)

            with open(save_path, "wb") as dest:
                dest.write(raw_bytes)

            cur.execute(
                """
                INSERT INTO upload_attempts
                    (company_id, username, saved_filename, orig_filename, file_hash, status, created_at, processed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (company_id, username, safe_name, orig_name, file_hash, status, now_str, processed_at),
            )

        cur.execute("COMMIT")
    except Exception:
        try:
            cur.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()

    return uploaded_count, duplicate_count


def _build_portal_status(username: str, role: str, company_id: str):
    _init_users_db()
    _backfill_global_hashes_and_attempts()

    db_records = _get_saved_db_records()
    saved_names_lower = {n.lower() for n, _ in db_records}
    output_stems_lower = (
        {p.stem.lower() for p in OUTPUT_DIR.glob("*") if p.is_file()}
        if OUTPUT_DIR.exists()
        else set()
    )

    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT saved_filename, company_id, username, status, created_at, COALESCE(processed_at, ''), COALESCE(failure_reason, '') FROM upload_attempts ORDER BY id DESC"
    )
    attempt_rows = cur.fetchall()
    conn.close()

    records_by_name = {}
    for saved_name, comp, u, st, created_at, processed_at, failure_reason in attempt_rows:
        if not _file_belongs_to_scope(saved_name, username, role, company_id):
            continue
        css = "uploaded" if st == "Uploaded" else ("remaining" if st == "Remaining" else "failed")
        records_by_name[saved_name.lower()] = {
            "name": saved_name,
            "company": comp,
            "uploaded_by": u,
            "status": st,
            "status_class": css,
            "updated": created_at,
            "processed_at": processed_at,
            "failure_reason": failure_reason,
            "locked": st in ("Duplicate", "Uploaded"),
        }

    folder_map = [
        (PROCESSED_DIR, "Uploaded", "uploaded"),
        (LEGACY_PROCESSED_DIR, "Uploaded", "uploaded"),
        (SKIPPED_DIR, "Duplicate", "failed"),
        (LEGACY_SKIPPED_DIR, "Duplicate", "failed"),
        (FAILED_DIR, "Failed", "failed"),
        (LEGACY_FAILED_DIR, "Failed", "failed"),
        (NEEDS_PW_DIR, "Failed", "failed"),
        (LEGACY_NEEDS_PW_DIR, "Failed", "failed"),
        (BASE_INCOMING, "Remaining", "remaining"),
    ]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for folder, status_label, css_class in folder_map:
        if not folder.exists():
            continue
        for file_path in folder.iterdir():
            if not file_path.is_file():
                continue
            if not _file_belongs_to_scope(file_path.name, username, role, company_id):
                continue

            key = file_path.name.lower()
            existing = records_by_name.get(key)
            if existing and existing.get("locked"):
                continue

            final_status, final_class = status_label, css_class
            if folder == BASE_INCOMING:
                if key in saved_names_lower or file_path.stem.lower() in output_stems_lower:
                    final_status, final_class = "Uploaded", "uploaded"

            if existing and existing["status"] == "Remaining" and final_status in ("Uploaded", "Failed", "Duplicate"):
                existing["status"] = final_status
                existing["status_class"] = final_class
                existing["processed_at"] = now_str
                existing["locked"] = final_status in ("Duplicate", "Uploaded")
                try:
                    c2 = _get_conn()
                    c2.execute(
                        "UPDATE upload_attempts SET status = ?, processed_at = ? WHERE saved_filename = ? AND status = 'Remaining'",
                        (final_status, now_str, file_path.name),
                    )
                    c2.commit()
                    c2.close()
                except Exception:
                    pass

    submissions = sorted(records_by_name.values(), key=lambda x: x["updated"], reverse=True)
    counts = {
        "total": len(submissions),
        "remaining": sum(1 for s in submissions if s["status"] == "Remaining"),
        "uploaded": sum(1 for s in submissions if s["status"] == "Uploaded"),
        "failed": sum(1 for s in submissions if s["status"] in ("Failed", "Duplicate")),
    }
    return submissions, counts


def _company_breakdown(submissions):
    summary = {}
    for s in submissions:
        comp = s.get("company", "Legacy / Unassigned")
        if comp not in summary:
            summary[comp] = {"company": comp, "total": 0, "uploaded": 0, "remaining": 0, "failed": 0}
        summary[comp]["total"] += 1
        if s["status"] == "Uploaded":
            summary[comp]["uploaded"] += 1
        elif s["status"] == "Remaining":
            summary[comp]["remaining"] += 1
        else:
            summary[comp]["failed"] += 1
    return sorted(summary.values(), key=lambda x: x["company"])


def _company_analytics(submissions):
    daily, monthly, by_emp = {}, {}, {}
    for s in submissions:
        ts = s.get("updated", "")
        day = ts[:10] if len(ts) >= 10 else "Unknown"
        month = ts[:7] if len(ts) >= 7 else "Unknown"
        emp = s.get("uploaded_by", "unknown")

        for bucket, key in ((daily, day), (monthly, month), (by_emp, emp)):
            if key not in bucket:
                bucket[key] = {"label": key, "total": 0, "uploaded": 0, "remaining": 0, "failed": 0, "duplicate": 0}
            bucket[key]["total"] += 1
            st = s.get("status")
            if st == "Uploaded":
                bucket[key]["uploaded"] += 1
            elif st == "Remaining":
                bucket[key]["remaining"] += 1
            elif st == "Duplicate":
                bucket[key]["duplicate"] += 1
            else:
                bucket[key]["failed"] += 1

    return (
        sorted(daily.values(), key=lambda x: x["label"], reverse=True)[:14],
        sorted(monthly.values(), key=lambda x: x["label"], reverse=True)[:12],
        sorted(by_emp.values(), key=lambda x: x["total"], reverse=True),
    )


def customer_login(request):
    _init_users_db()
    error = ""
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "").strip()
        user = _get_user(username)
        if user and not user.get("is_active", True):
            error = "Your account has been deactivated. Contact your Company Admin."
        elif user and check_password(password, user["password_hash"]):
            role = user["role"]
            company_id = user["company_id"]
            _log_audit(username, role, "LOGIN", company_id, "Successful login")
            response = redirect(_role_home(role))
            response.set_signed_cookie("portal_user", username, httponly=True)
            response.set_signed_cookie("portal_role", role, httponly=True)
            response.set_signed_cookie("portal_company", company_id, httponly=True)
            return response
        else:
            error = "Invalid username or password."
    return render(request, "customer_login.html", {"error": error})


def customer_logout(request):
    username = request.get_signed_cookie("portal_user", default="unknown")
    role = request.get_signed_cookie("portal_role", default="unknown")
    company_id = request.get_signed_cookie("portal_company", default="KAN")
    if username != "unknown":
        _log_audit(username, role, "LOGOUT", company_id, "Signed out")
    response = redirect("customer_login")
    response.delete_cookie("portal_user")
    response.delete_cookie("portal_role")
    response.delete_cookie("portal_company")
    return response


def super_dashboard(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="KAN")
    if not username or not role:
        return redirect("customer_login")
    if role != "super_user":
        return redirect(_role_home(role))

    message = ""
    error = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        conn = _get_conn()
        cur = conn.cursor()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            if action == "create_company":
                cid = request.POST.get("company_id", "").strip().replace(" ", "_")
                dname = request.POST.get("display_name", "").strip() or cid
                plan = request.POST.get("plan", "Standard").strip()
                if cid:
                    cur.execute(
                        "INSERT INTO companies (company_id, display_name, status, plan, created_at) VALUES (?, ?, 'Active', ?, ?)",
                        (cid, dname, plan, now_str),
                    )
                    conn.commit()
                    _log_audit(username, role, "CREATE_COMPANY", cid, f"Plan: {plan}")
                    message = f"Company '{cid}' created."
            elif action == "toggle_company":
                cid = request.POST.get("company_id", "").strip()
                new_status = request.POST.get("new_status", "Active").strip()
                cur.execute("UPDATE companies SET status = ? WHERE company_id = ?", (new_status, cid))
                conn.commit()
                _log_audit(username, role, "UPDATE_COMPANY_STATUS", cid, f"Status -> {new_status}")
                message = f"Company '{cid}' marked {new_status}."
            elif action == "save_settings":
                app_name = request.POST.get("app_name", "InvoiceAI").strip() or "InvoiceAI"
                allow_reg = request.POST.get("allow_registrations", "Yes").strip()
                cur.execute(
                    "UPDATE platform_settings SET app_name = ?, allow_registrations = ?, updated_at = ? WHERE id = 1",
                    (app_name, allow_reg, now_str),
                )
                conn.commit()
                _log_audit(username, role, "UPDATE_SETTINGS", "Global", f"app_name={app_name}, allow_reg={allow_reg}")
                message = "Global platform settings saved."
        except sqlite3.IntegrityError:
            error = "That company ID already exists."
        finally:
            conn.close()

    submissions, counts = _build_portal_status(username, role, company_id)
    company_stats = _company_breakdown(submissions)
    users = _list_all_users()
    companies = _list_companies()
    audit_logs = _list_audit_logs(30)
    settings_data = _get_settings()

    return render(
        request,
        "super_dashboard.html",
        {
            "username": username,
            "role": role,
            "company_id": company_id,
            "counts": counts,
            "company_stats": company_stats,
            "users": users,
            "companies": companies,
            "audit_logs": audit_logs,
            "settings_data": settings_data,
            "admin_count": sum(1 for u in users if u["role"] == "admin"),
            "comp_admin_count": sum(1 for u in users if u["role"] == "company_admin"),
            "user_count": len(users),
            "active_companies": sum(1 for c in companies if c["status"] == "Active"),
            "pending_companies": sum(1 for c in companies if c["status"] == "Pending"),
            "submissions": submissions[:15],
            "message": message,
            "error": error,
        },
    )


def admin_dashboard(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="KAN")
    if not username or not role:
        return redirect("customer_login")
    if role not in ("super_user", "admin"):
        return redirect(_role_home(role))

    message = ""
    error = ""
    if request.method == "POST":
        action = request.POST.get("action", "")
        conn = _get_conn()
        cur = conn.cursor()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            if action == "create_company_admin":
                new_u = request.POST.get("new_username", "").strip()
                new_p = request.POST.get("new_password", "").strip()
                new_c = request.POST.get("new_company", "").strip().replace(" ", "_")
                if not new_u or not new_p or not new_c:
                    error = "Username, password, and company are required."
                else:
                    cur.execute(
                        "INSERT INTO portal_users (username, password_hash, role, company_id, created_at) VALUES (?, ?, 'company_admin', ?, ?)",
                        (new_u, make_password(new_p), new_c, now_str),
                    )
                    conn.commit()
                    _log_audit(username, role, "CREATE_COMPANY_ADMIN", new_u, f"Company: {new_c}")
                    message = f"Company Admin '{new_u}' assigned to '{new_c}'."
            elif action == "create_ticket":
                cid = request.POST.get("company_id", "Company_A").strip()
                subj = request.POST.get("subject", "").strip()
                if subj:
                    cur.execute(
                        "INSERT INTO support_tickets (company_id, submitted_by, subject, status, created_at) VALUES (?, ?, ?, 'Open', ?)",
                        (cid, username, subj, now_str),
                    )
                    conn.commit()
                    _log_audit(username, role, "CREATE_TICKET", cid, subj)
                    message = "Support ticket logged."
            elif action == "update_ticket":
                tid = request.POST.get("ticket_id", "")
                new_status = request.POST.get("new_status", "Resolved").strip()
                cur.execute("UPDATE support_tickets SET status = ? WHERE id = ?", (new_status, tid))
                conn.commit()
                _log_audit(username, role, "UPDATE_TICKET", f"#{tid}", f"Status -> {new_status}")
                message = f"Ticket #{tid} marked {new_status}."
        except sqlite3.IntegrityError:
            error = "Username already exists."
        finally:
            conn.close()

    submissions, counts = _build_portal_status(username, role, company_id)
    company_stats = _company_breakdown(submissions)
    users = _list_all_users()
    companies = _list_companies()
    tickets = _list_tickets(20)

    return render(
        request,
        "admin_dashboard.html",
        {
            "username": username,
            "role": role,
            "company_id": company_id,
            "counts": counts,
            "company_stats": company_stats,
            "companies": companies,
            "users": users,
            "tickets": tickets,
            "active_companies": sum(1 for c in companies if c["status"] == "Active"),
            "pending_companies": sum(1 for c in companies if c["status"] == "Pending"),
            "open_tickets": sum(1 for t in tickets if t["status"] != "Resolved"),
            "comp_admin_count": sum(1 for u in users if u["role"] == "company_admin"),
            "submissions": submissions[:20],
            "message": message,
            "error": error,
        },
    )


def company_dashboard(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="Company_A")
    if not username or not role:
        return redirect("customer_login")
    if role not in ("super_user", "admin", "company_admin"):
        return redirect(_role_home(role))

    _init_users_db()
    message = ""
    error = ""

    if request.method == "POST":
        action = request.POST.get("action", "upload")
        if action == "toggle_employee":
            target = request.POST.get("target_username", "").strip()
            new_active = 1 if request.POST.get("new_active") == "1" else 0
            conn = _get_conn()
            cur = conn.cursor()
            cur.execute(
                "UPDATE portal_users SET is_active = ? WHERE username = ? AND company_id = ? AND role = 'user'",
                (new_active, target, company_id),
            )
            if cur.rowcount:
                conn.commit()
                _log_audit(username, role, "TOGGLE_EMPLOYEE", target, f"is_active={new_active} ({company_id})")
                message = f"Employee '{target}' {'activated' if new_active else 'deactivated'}."
            else:
                error = "Unauthorized or employee not found in your company."
            conn.close()
        elif action == "save_company_settings":
            dname = request.POST.get("display_name", "").strip() or company_id
            vdomain = request.POST.get("verified_domain", "").strip().lower()
            nemail = request.POST.get("notify_email", "").strip()
            conn = _get_conn()
            cur = conn.cursor()
            cur.execute(
                "UPDATE companies SET display_name = ?, verified_domain = ?, notify_email = ? WHERE company_id = ?",
                (dname, vdomain, nemail, company_id),
            )
            conn.commit()
            conn.close()
            _log_audit(username, role, "UPDATE_COMPANY_SETTINGS", company_id, f"domain={vdomain}")
            message = "Company settings saved."
        else:
            files = request.FILES.getlist("invoice_files")
            new_count, dup_count = _save_uploaded_files_with_dup_check(files, username, company_id)
            parts = []
            if new_count:
                parts.append(f"{new_count} new queued for extraction")
            if dup_count:
                parts.append(f"{dup_count} duplicate (already in database)")
            message = " | ".join(parts)

    submissions, _ = _build_portal_status(username, role, company_id)
    counts = {
        "total": len(submissions),
        "uploaded": sum(1 for s in submissions if s["status"] == "Uploaded"),
        "remaining": sum(1 for s in submissions if s["status"] == "Remaining"),
        "failed": sum(1 for s in submissions if s["status"] == "Failed"),
        "duplicate": sum(1 for s in submissions if s["status"] == "Duplicate"),
    }
    daily_stats, monthly_stats, emp_stats = _company_analytics(submissions)

    conn = _get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT username, role, COALESCE(email,''), COALESCE(is_active,1), created_at FROM portal_users WHERE company_id = ? ORDER BY role, username",
        (company_id,),
    )
    emp_rows = cur.fetchall()
    cur.execute(
        "SELECT company_id, display_name, status, plan, COALESCE(verified_domain,''), COALESCE(notify_email,'') FROM companies WHERE company_id = ?",
        (company_id,),
    )
    comp_row = cur.fetchone()
    conn.close()

    inv_count_map = {e["label"]: e["total"] for e in emp_stats}
    employees = [
        {
            "username": r[0],
            "role": r[1],
            "email": r[2] or "—",
            "is_active": bool(r[3]),
            "created_at": r[4],
            "invoice_count": inv_count_map.get(r[0], 0),
        }
        for r in emp_rows
    ]
    company_info = {
        "company_id": comp_row[0] if comp_row else company_id,
        "display_name": comp_row[1] if comp_row else company_id,
        "status": comp_row[2] if comp_row else "Active",
        "plan": comp_row[3] if comp_row else "Standard",
        "verified_domain": comp_row[4] if comp_row else "",
        "notify_email": comp_row[5] if comp_row else "",
    }

    return render(
        request,
        "company_dashboard.html",
        {
            "username": username,
            "role": role,
            "company_id": company_id,
            "company_info": company_info,
            "counts": counts,
            "submissions": submissions,
            "employees": employees,
            "daily_stats": daily_stats,
            "monthly_stats": monthly_stats,
            "emp_stats": emp_stats,
            "message": message,
            "error": error,
        },
    )


def company_export_excel(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="Company_A")
    if not username or not role:
        return redirect("customer_login")
    if role not in ("super_user", "admin", "company_admin"):
        return redirect(_role_home(role))

    report_type = request.GET.get("type", "all")
    submissions, _ = _build_portal_status(username, role, company_id)
    if report_type == "failed":
        submissions = [s for s in submissions if s["status"] in ("Failed", "Duplicate")]

    df = (
        pd.DataFrame(submissions)
        if submissions
        else pd.DataFrame(columns=["name", "uploaded_by", "status", "updated"])
    )
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Invoices")
    buf.seek(0)
    resp = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{company_id}_{report_type}_report.xlsx"'
    return resp


def company_download_invoice(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="Company_A")
    if not username or not role:
        return redirect("customer_login")
    if role not in ("super_user", "admin", "company_admin"):
        return redirect(_role_home(role))

    filename = request.GET.get("filename", "").strip()
    if not filename or "/" in filename or "\\" in filename:
        return JsonResponse({"error": "invalid filename"}, status=400)
    if not _file_belongs_to_scope(filename, username, role, company_id):
        return JsonResponse({"error": "forbidden"}, status=403)

    for folder in (
        BASE_INCOMING,
        PROCESSED_DIR,
        LEGACY_PROCESSED_DIR,
        SKIPPED_DIR,
        LEGACY_SKIPPED_DIR,
        FAILED_DIR,
        LEGACY_FAILED_DIR,
        NEEDS_PW_DIR,
        LEGACY_NEEDS_PW_DIR,
    ):
        target = folder / filename
        if target.exists() and target.is_file():
            return FileResponse(open(target, "rb"), as_attachment=True, filename=filename)

    return JsonResponse({"error": "file not found on disk"}, status=404)


def customer_portal(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="KAN")
    if not username or not role:
        return redirect("customer_login")

    message = ""
    if request.method == "POST":
        files = request.FILES.getlist("invoice_files")
        new_count, dup_count = _save_uploaded_files_with_dup_check(files, username, company_id)
        parts = []
        if new_count:
            parts.append(f"{new_count} new queued for extraction")
        if dup_count:
            parts.append(f"{dup_count} duplicate (already in database)")
        message = " | ".join(parts)

    submissions, counts = _build_portal_status(username, role, company_id)
    return render(
        request,
        "customer_portal.html",
        {
            "submissions": submissions,
            "counts": counts,
            "message": message,
            "username": username,
            "role": role,
            "company_id": company_id,
        },
    )


def customer_status_api(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="KAN")
    if not username or not role:
        return JsonResponse({"error": "unauthorized"}, status=401)
    submissions, counts = _build_portal_status(username, role, company_id)
    return JsonResponse({"submissions": submissions, "counts": counts})


def customer_delete_invoice(request):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST required"}, status=405)

    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    company_id = request.get_signed_cookie("portal_company", default="KAN")
    if not username or not role:
        return JsonResponse({"ok": False, "error": "unauthorized"}, status=401)

    filename = request.POST.get("filename", "").strip()
    if not filename or "/" in filename or "\\" in filename:
        return JsonResponse({"ok": False, "error": "invalid filename"}, status=400)
    if not _file_belongs_to_scope(filename, username, role, company_id):
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)

    deleted_any = False
    for folder in (
        BASE_INCOMING,
        PROCESSED_DIR,
        LEGACY_PROCESSED_DIR,
        SKIPPED_DIR,
        LEGACY_SKIPPED_DIR,
        FAILED_DIR,
        LEGACY_FAILED_DIR,
        NEEDS_PW_DIR,
        LEGACY_NEEDS_PW_DIR,
    ):
        target = folder / filename
        if target.exists() and target.is_file():
            target.unlink()
            deleted_any = True

    if DB_PATH.exists():
        try:
            conn = _get_conn()
            cur = conn.cursor()
            cur.execute("DELETE FROM upload_attempts WHERE saved_filename = ?", (filename,))
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='exported_invoices'")
            if cur.fetchone():
                cur.execute("PRAGMA table_info(exported_invoices)")
                cols = [r[1] for r in cur.fetchall()]
                if len(cols) > 1:
                    cur.execute(f'DELETE FROM exported_invoices WHERE "{cols[1]}" = ?', (filename,))
            conn.commit()
            conn.close()
        except Exception:
            pass

    _log_audit(username, role, "DELETE_INVOICE", filename, f"Scope: {company_id}")
    return JsonResponse({"ok": True, "deleted": deleted_any})


def manage_users(request):
    username = request.get_signed_cookie("portal_user", default=None)
    role = request.get_signed_cookie("portal_role", default=None)
    if not username or not role:
        return redirect("customer_login")
    if role != "super_user":
        return redirect(_role_home(role))

    message = ""
    error = ""
    if request.method == "POST":
        action = request.POST.get("action", "create")
        if action == "delete":
            target_user = request.POST.get("target_username", "").strip()
            if target_user == username:
                error = "You cannot delete your own active super_user account."
            elif target_user:
                conn = _get_conn()
                cur = conn.cursor()
                cur.execute("DELETE FROM portal_users WHERE username = ?", (target_user,))
                conn.commit()
                conn.close()
                _log_audit(username, role, "DELETE_USER", target_user, "Removed account")
                message = f"Deleted user '{target_user}'."
        else:
            new_user = request.POST.get("new_username", "").strip()
            new_pw = request.POST.get("new_password", "").strip()
            new_role = request.POST.get("new_role", "user").strip()
            new_company = request.POST.get("new_company", "KAN").strip().replace(" ", "_")

            if not new_user or not new_pw or not new_company:
                error = "Username, password, and company ID are required."
            elif new_role not in VALID_ROLES:
                error = "Invalid role selected."
            else:
                try:
                    conn = _get_conn()
                    cur = conn.cursor()
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    cur.execute(
                        "INSERT INTO portal_users (username, password_hash, role, company_id, created_at) VALUES (?, ?, ?, ?, ?)",
                        (new_user, make_password(new_pw), new_role, new_company, now_str),
                    )
                    conn.commit()
                    conn.close()
                    _log_audit(username, role, "CREATE_USER", new_user, f"Role: {new_role}, Company: {new_company}")
                    message = f"Created '{new_user}' ({new_role}) under '{new_company}'."
                except sqlite3.IntegrityError:
                    error = f"Username '{new_user}' already exists."

    users = _list_all_users()
    return render(
        request,
        "manage_users.html",
        {"username": username, "role": role, "users": users, "message": message, "error": error},
    )