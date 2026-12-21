import json
import os
import re
import sqlite3
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()


def _find_invoice_no(parsed_data: dict) -> str:
    for key in ("Invoice_No", "invoice_no", "Invoice No", "Bill No", "Credit Note No"):
        val = parsed_data.get(key)
        if val not in (None, "", "-", "—"):
            return str(val).strip()

    raw = str(parsed_data.get("Raw_Text") or "")
    match = re.search(
        r"(?:invoice\s*(?:no\.?|number|#)|bill\s*(?:no\.?|#)|credit\s*note\s*(?:no\.?|#))\s*[:\-]?\s*([A-Za-z0-9/\-_]+)",
        raw,
        re.IGNORECASE,
    )
    if match:
        return match.group(1).strip()

    return ""


def _extract_fields(parsed_data: dict, filename: str = ""):
    return (
        filename,
        _find_invoice_no(parsed_data),
        str(parsed_data.get("Total_Amount") or parsed_data.get("total_amount") or ""),
        str(parsed_data.get("Invoice_Type") or parsed_data.get("invoice_type") or ""),
        str(parsed_data.get("Language") or parsed_data.get("language") or ""),
        json.dumps(parsed_data, ensure_ascii=False),
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


def save_to_sqlite(parsed_data: dict, filename: str = "") -> str:
    db_path = os.getenv("SQLITE_DB_PATH", "db.sqlite3")
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS exported_invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT,
                invoice_no TEXT,
                total_amount TEXT,
                invoice_type TEXT,
                language TEXT,
                extracted_json TEXT,
                created_at TEXT
            )
        """)
        fields = _extract_fields(parsed_data, filename)
        invoice_no = fields[1]

        # Duplicate check by invoice_no (or filename if invoice_no is blank)
        if invoice_no:
            cur.execute("SELECT 1 FROM exported_invoices WHERE invoice_no = ? LIMIT 1", (invoice_no,))
            if cur.fetchone():
                return f"Duplicate ({invoice_no})"
        else:
            cur.execute("SELECT 1 FROM exported_invoices WHERE filename = ? LIMIT 1", (filename,))
            if cur.fetchone():
                return "Duplicate (file)"

        cur.execute("""
            INSERT INTO exported_invoices
            (filename, invoice_no, total_amount, invoice_type, language, extracted_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, fields)
        conn.commit()
        return "Saved"
    finally:
        conn.close()


def save_to_mysql(parsed_data: dict, filename: str = "") -> str:
    user = os.getenv("MYSQL_USER")
    password = os.getenv("MYSQL_PASSWORD")
    if not (user and password):
        return "Skipped (no credentials)"

    import pymysql
    conn = pymysql.connect(
        host=os.getenv("MYSQL_HOST", "localhost"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=user,
        password=password,
        database=os.getenv("MYSQL_DATABASE", "invoice_db"),
    )
    try:
        fields = _extract_fields(parsed_data, filename)
        invoice_no = fields[1]
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS exported_invoices (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    filename VARCHAR(255),
                    invoice_no VARCHAR(100),
                    total_amount VARCHAR(100),
                    invoice_type VARCHAR(100),
                    language VARCHAR(50),
                    extracted_json LONGTEXT,
                    created_at VARCHAR(50)
                )
            """)
            if invoice_no:
                cur.execute("SELECT 1 FROM exported_invoices WHERE invoice_no = %s LIMIT 1", (invoice_no,))
                if cur.fetchone():
                    return f"Duplicate ({invoice_no})"
            cur.execute("""
                INSERT INTO exported_invoices
                (filename, invoice_no, total_amount, invoice_type, language, extracted_json, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, fields)
        conn.commit()
        return "Saved"
    finally:
        conn.close()


def save_to_oracle(parsed_data: dict, filename: str = "") -> str:
    user = os.getenv("ORACLE_USER")
    password = os.getenv("ORACLE_PASSWORD")
    dsn = os.getenv("ORACLE_DSN")
    if not (user and password and dsn):
        return "Skipped (no credentials)"

    import oracledb
    conn = oracledb.connect(user=user, password=password, dsn=dsn)
    try:
        fields = _extract_fields(parsed_data, filename)
        invoice_no = fields[1]
        cur = conn.cursor()
        cur.execute("""
            BEGIN
                EXECUTE IMMEDIATE '
                    CREATE TABLE exported_invoices (
                        id NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                        filename VARCHAR2(255),
                        invoice_no VARCHAR2(100),
                        total_amount VARCHAR2(100),
                        invoice_type VARCHAR2(100),
                        language VARCHAR2(50),
                        extracted_json CLOB,
                        created_at VARCHAR2(50)
                    )';
            EXCEPTION
                WHEN OTHERS THEN
                    IF SQLCODE != -955 THEN RAISE; END IF;
            END;
        """)
        if invoice_no:
            cur.execute("SELECT 1 FROM exported_invoices WHERE invoice_no = :1 FETCH FIRST 1 ROWS ONLY", (invoice_no,))
            if cur.fetchone():
                return f"Duplicate ({invoice_no})"
        cur.execute("""
            INSERT INTO exported_invoices
            (filename, invoice_no, total_amount, invoice_type, language, extracted_json, created_at)
            VALUES (:1, :2, :3, :4, :5, :6, :7)
        """, fields)
        conn.commit()
        return "Saved"
    finally:
        conn.close()


def save_to_snowflake(parsed_data: dict, filename: str = "") -> str:
    account = os.getenv("SNOWFLAKE_ACCOUNT")
    user = os.getenv("SNOWFLAKE_USER")
    password = os.getenv("SNOWFLAKE_PASSWORD")
    if not (account and user and password):
        return "Skipped (no credentials)"

    import snowflake.connector
    conn = snowflake.connector.connect(
        account=account,
        user=user,
        password=password,
        warehouse=os.getenv("SNOWFLAKE_WAREHOUSE"),
        database=os.getenv("SNOWFLAKE_DATABASE"),
        schema=os.getenv("SNOWFLAKE_SCHEMA", "PUBLIC"),
    )
    try:
        fields = _extract_fields(parsed_data, filename)
        invoice_no = fields[1]
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS exported_invoices (
                filename VARCHAR,
                invoice_no VARCHAR,
                total_amount VARCHAR,
                invoice_type VARCHAR,
                language VARCHAR,
                extracted_json VARCHAR,
                created_at VARCHAR
            )
        """)
        if invoice_no:
            cur.execute("SELECT 1 FROM exported_invoices WHERE invoice_no = %s LIMIT 1", (invoice_no,))
            if cur.fetchone():
                return f"Duplicate ({invoice_no})"
        cur.execute("""
            INSERT INTO exported_invoices
            (filename, invoice_no, total_amount, invoice_type, language, extracted_json, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, fields)
        conn.commit()
        return "Saved"
    finally:
        conn.close()


def push_to_all_databases(parsed_data: dict, filename: str = "") -> dict:
    """Runs every configured database exporter and reports per-DB status."""
    targets = {
        "sqlite": save_to_sqlite,
        "mysql": save_to_mysql,
        "oracle": save_to_oracle,
        "snowflake": save_to_snowflake,
    }
    results = {}
    for db_name, func in targets.items():
        try:
            results[db_name] = func(parsed_data, filename)
        except Exception as e:
            results[db_name] = f"Error: {e}"
    return results