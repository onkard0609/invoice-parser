import sqlite3
import hashlib
from datetime import datetime
from pathlib import Path

DB_PATH = Path("invoice_workflow.db")

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()

def init_workflow_db():
    conn = get_conn()
    cur = conn.cursor()

    # 1. Users & Access Levels
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            full_name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('super_user', 'admin', 'normal_user')),
            department TEXT DEFAULT 'General',
            is_active INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)

    # 2. Invoices (Placeholder -> Submit -> Approval -> Accounts -> Paid)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_name TEXT NOT NULL,
            invoice_number TEXT,
            invoice_date TEXT,
            due_date TEXT,
            vendor_name TEXT,
            customer_name TEXT,
            currency TEXT DEFAULT 'INR',
            subtotal_amount REAL DEFAULT 0,
            tax_amount REAL DEFAULT 0,
            total_amount REAL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'placeholder'
                CHECK(status IN (
                    'placeholder', 'submitted', 'pending_high_approval',
                    'approved', 'rejected', 'paid', 'duplicate', 'needs_password', 'failed'
                )),
            requires_high_approval INTEGER DEFAULT 0,  -- 1 if total_amount > 10000
            is_urgent INTEGER DEFAULT 0,               -- 1 for 24h urgent SLA
            uploaded_by INTEGER NOT NULL,
            reviewed_by INTEGER,
            rejection_reason TEXT,
            extracted_json TEXT,
            submitted_at TEXT,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (uploaded_by) REFERENCES users(id),
            FOREIGN KEY (reviewed_by) REFERENCES users(id)
        )
    """)

    # 3. Audit Trail / Status History
    cur.execute("""
        CREATE TABLE IF NOT EXISTS invoice_status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invoice_id INTEGER NOT NULL,
            old_status TEXT,
            new_status TEXT NOT NULL,
            changed_by INTEGER NOT NULL,
            comment TEXT,
            changed_at TEXT NOT NULL,
            FOREIGN KEY (invoice_id) REFERENCES invoices(id),
            FOREIGN KEY (changed_by) REFERENCES users(id)
        )
    """)

    # Seed 4 starter accounts so you can test all 3 roles right away
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    starter_users = [
        ("superadmin", "System Owner", "owner@kan.local", hash_password("super123"), "super_user", "Management", 1, now),
        ("admin_acc", "Accounts Lead", "accounts@kan.local", hash_password("admin123"), "admin", "Accounts", 1, now),
        ("emp_a", "Employee A", "emp_a@kan.local", hash_password("emp123"), "normal_user", "Operations", 1, now),
        ("emp_b", "Employee B", "emp_b@kan.local", hash_password("emp123"), "normal_user", "IT", 1, now),
    ]
    cur.executemany("""
        INSERT OR IGNORE INTO users
        (username, full_name, email, password_hash, role, department, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, starter_users)

    conn.commit()
    conn.close()
    print(f"[OK] Workflow DB initialized at: {DB_PATH.resolve()}")

if __name__ == "__main__":
    init_workflow_db()