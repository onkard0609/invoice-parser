import os
import sqlite3
import sqlalchemy as sa
import config


def save_to_sqlite(structured: dict, db_path=None):
    db_path = db_path or config.SQLITE_PATH
    engine = sa.create_engine(f"sqlite:///{db_path}")
    meta = sa.MetaData()
    table = sa.Table(
        "parsed_kv",
        meta,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("pdf_file", sa.String),
        sa.Column("field_name", sa.String),
        sa.Column("field_value", sa.Text),
    )
    meta.create_all(engine)

    # store flat kvs
    kvs = []
    for k, v in structured.items():
        if k in ("Tables", "Blocks"):
            continue
        kvs.append({
            "pdf_file": structured.get("PDF_File"),
            "field_name": k,
            "field_value": str(v),
        })

    if kvs:
        with engine.begin() as conn:
            conn.execute(table.insert(), kvs)

    return db_path


def init_password_table(db_path=None):
    db_path = db_path or config.SQLITE_PATH
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS vendor_passwords (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_key TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def save_vendor_password(sender_key: str, password: str, db_path=None):
    key = sender_key.strip().lower()
    if not key or not password:
        return
    db_path = db_path or config.SQLITE_PATH
    init_password_table(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO vendor_passwords (sender_key, password) VALUES (?, ?) "
            "ON CONFLICT(sender_key) DO UPDATE SET password = excluded.password",
            (key, password),
        )


def get_candidate_passwords(sender_email: str = "", extra_hints=None, db_path=None) -> list[str]:
    """Returns candidate PDF passwords in priority order."""
    db_path = db_path or config.SQLITE_PATH
    init_password_table(db_path)
    candidates = []

    if extra_hints:
        candidates.extend([h for h in extra_hints if h])

    if sender_email:
        email_low = sender_email.strip().lower()
        domain = f"@{email_low.split('@')[-1]}" if "@" in email_low else ""
        with sqlite3.connect(db_path) as conn:
            for key in (email_low, domain):
                if key:
                    row = conn.execute(
                        "SELECT password FROM vendor_passwords WHERE sender_key = ?",
                        (key,),
                    ).fetchone()
                    if row and row[0] not in candidates:
                        candidates.append(row[0])

    # Fallback: common company IDs/passwords from .env
    raw = os.getenv("PDF_PASSWORDS", "")
    for p in raw.split(","):
        p = p.strip()
        if p and p not in candidates:
            candidates.append(p)

    return candidates