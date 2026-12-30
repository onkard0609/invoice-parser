import hashlib
import re
import sqlite3
import time
import shutil
import json
from io import StringIO
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
import pandas as pd
import requests
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from pdfminer.pdfdocument import PDFPasswordIncorrect

load_dotenv(override=True)

from extractor import extract_everything, SUPPORTED_EXTS
from db_exporter import push_to_all_databases
from parser_web.views import (
    OUTPUT_DIR,
    BATCH_DIR,
    rebuild_master_excel,
)

BASE_DIR = Path(__file__).resolve().parent
WATCH_DIR = BASE_DIR / "incoming_invoices"
PROCESSED_DIR = BASE_DIR / "processed"
SKIPPED_DIR = BASE_DIR / "skipped"
FAILED_DIR = BASE_DIR / "failed"
NEEDS_PWD_DIR = BASE_DIR / "needs_password"
DB_PATH = BASE_DIR / "db.sqlite3"

for d in (
    WATCH_DIR,
    PROCESSED_DIR,
    SKIPPED_DIR,
    FAILED_DIR,
    NEEDS_PWD_DIR,
    Path(OUTPUT_DIR),
    Path(BATCH_DIR),
):
    d.mkdir(parents=True, exist_ok=True)


def _sha256_path(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _update_upload_attempt_status(filename: str, status: str, file_hash: str = "", failure_reason: str = ""):
    """Sync upload_attempts and global_invoice_hashes in SQLite."""
    if not DB_PATH.exists():
        return
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='upload_attempts'")
        if cur.fetchone():
            cur.execute(
                """
                UPDATE upload_attempts
                SET status = ?, processed_at = ?, failure_reason = ?
                WHERE saved_filename = ?
                """,
                (status, now_str, failure_reason, filename),
            )
        if status == "Uploaded" and file_hash:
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
            cur.execute(
                """
                INSERT OR IGNORE INTO global_invoice_hashes (file_hash, first_filename, status, created_at)
                VALUES (?, ?, 'Uploaded', ?)
                """,
                (file_hash, filename, now_str),
            )
        conn.commit()
        conn.close()
    except Exception as exc:
        print(f"[AUTO] Warning: could not update SQLite status for {filename}: {exc}")


OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "qwen2.5:3b"
_HEADER_CACHE = {}

LABEL_ALIASES = {
    "pdf_file": "File_Name",
    "document_type": "Document_Type",
    "invoicetype": "Document_Type",
    "invoiceno": "Invoice_Number",
    "invoice_no": "Invoice_Number",
    "factuurnummer": "Invoice_Number",
    "rechnungsnummer": "Invoice_Number",
    "invoicedate": "Invoice_Date",
    "invoice_date": "Invoice_Date",
    "issue_date": "Invoice_Date",
    "factuurdatum": "Invoice_Date",
    "duedate": "Due_Date",
    "due_date": "Due_Date",
    "vervaldatum": "Due_Date",
    "vendor_name": "Vendor_Name",
    "leverancier": "Vendor_Name",
    "firm": "Vendor_Name",
    "customer_name": "Customer_Name",
    "email_address": "Email_Address",
    "email": "Email_Address",
    "e_mail": "Email_Address",
    "currency": "Currency",
    "valuta": "Currency",
    "subtotal": "Subtotal_Amount",
    "subtotal_amount": "Subtotal_Amount",
    "subtotaal_excl_btw": "Subtotal_Amount",
    "tax_amount": "Tax_Amount",
    "btw_21": "Tax_Amount",
    "uk_vat_20": "Tax_Amount",
    "total_amount": "Total_Amount",
    "total_due": "Total_Amount",
    "totaal_te_betalen": "Total_Amount",
    "grandtotal": "Total_Amount",
    "gstin": "Vendor_GSTIN",
    "vat_no": "Vendor_GSTIN",
    "btw_nummer": "Vendor_GSTIN",
    "btw_nummer_2": "Customer_GSTIN",
    "payment_mode": "Payment_Method",
    "payment_method": "Payment_Method",
    "payment_status": "Payment_Status",
    "bank": "Bank_Name",
    "bank_name": "Bank_Name",
    "bank_details": "Bank_Details",
    "iban": "IBAN",
    "line_items_count": "Line_Item_Count",
    "line_items_json": "Line_Items",
    "footer_note": "Footer_Note",
    "extraction_engine": "Extraction_Engine",
    "uploaded_at": "Processed_At",
}

INTERNAL_ONLY = {"Blocks", "Tables", "Raw_Text", "Line_Count", "Word_Count"}


def _clean_value(val) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s in ("", "-", "None", "nan", "null", "{", "}", "[", "]", "},", "],"):
        return ""
    s = re.sub(r"^#+\s*", "", s)
    s = re.sub(r"^\*\*|\*\*$", "", s).strip()
    s = s.rstrip(",").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1].strip()
    return s


def _to_float(val) -> float:
    if val is None or val == "" or val == "-":
        return 0.0
    cleaned = re.sub(r"[^0-9.\-]", "", str(val))
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def fix_structured_totals(structured: dict, file_path: Path) -> dict:
    ext = file_path.suffix.lower()
    raw_text = str(structured.get("Raw_Text", ""))

    csv_handled = False
    if ext == ".csv":
        try:
            df = pd.read_csv(file_path).fillna(0)
            if "Taxable_Amount_INR" in df.columns:
                structured["Subtotal"] = round(float(df["Taxable_Amount_INR"].sum()), 2)
            if "GST_Amount_INR" in df.columns:
                structured["Tax_Amount"] = round(float(df["GST_Amount_INR"].sum()), 2)
                csv_handled = True
            if "Line_Total_INR" in df.columns:
                structured["Total_Amount"] = round(float(df["Line_Total_INR"].sum()), 2)
                csv_handled = True
        except Exception:
            pass
    elif ext in {".md", ".txt"} and "GST_Amount_INR" in raw_text and "Line_Total_INR" in raw_text:
        try:
            df = pd.read_csv(StringIO(raw_text)).fillna(0)
            if "Taxable_Amount_INR" in df.columns:
                structured["Subtotal"] = round(float(df["Taxable_Amount_INR"].sum()), 2)
            if "GST_Amount_INR" in df.columns:
                structured["Tax_Amount"] = round(float(df["GST_Amount_INR"].sum()), 2)
            if "Line_Total_INR" in df.columns:
                structured["Total_Amount"] = round(float(df["Line_Total_INR"].sum()), 2)
            csv_handled = True
        except Exception:
            pass

    if not csv_handled and ext in {".xlsx", ".xls"}:
        items_raw = structured.get("Line_Items_JSON", "[]")
        try:
            items = json.loads(items_raw) if isinstance(items_raw, str) else items_raw
        except Exception:
            items = []

        if items:
            subtotal = sum(_to_float(it.get("amount")) for it in items)
            m = re.search(r"(?:IGST|GST|VAT)\s*\(?\s*(\d+(?:\.\d+)?)\s*%", raw_text, re.I)
            rate = float(m.group(1)) / 100.0 if m else 0.0
            tax = round(subtotal * rate, 2)
            structured["Subtotal"] = round(subtotal, 2)
            structured["Tax_Amount"] = tax
            structured["Total_Amount"] = round(subtotal + tax, 2)

    return structured


def ask_ollama_for_header(text: str) -> str:
    clean_text = text.strip()
    if clean_text in _HEADER_CACHE:
        return _HEADER_CACHE[clean_text]

    prompt = (
        "You are an invoice data expert. Read this single line from an invoice "
        "and return ONLY a short, accurate 1 to 3 word Excel column header in "
        "Title_Case_With_Underscores describing EXACTLY what this line is. "
        "Do NOT explain. Return ONLY the header name.\n\n"
        f"Line: {clean_text}"
    )

    try:
        resp = requests.post(
            OLLAMA_URL,
            json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False},
            timeout=15,
        )
        raw = resp.json().get("response", "").strip().splitlines()[0]
        header = re.sub(r"[^a-zA-Z0-9]+", "_", raw).strip("_").title()
        if not header:
            header = "Invoice_Line"
    except Exception:
        header = "Invoice_Line"

    _HEADER_CACHE[clean_text] = header
    return header


def classify_plain_text(text: str) -> str:
    t = str(text).strip()
    tl = t.lower()

    if not t or t in ("-", "{", "}", "[", "]", "},", "],") or set(t) <= {"-", "=", "_", " ", "|", ":"}:
        return ""

    if "," in t and t.count(",") >= 5:
        if any(h in tl for h in ("invoice_no", "item_description", "unit_price", "hsn_code")):
            return "CSV_Header_Row"
        return "CSV_Data_Row"

    if re.search(r"[\w.\-]+@[\w.\-]+\.\w+", t):
        return "Email_Address"
    if re.search(r"\b(\+?\d{1,3}[\s\-]?)?\d{10}\b", t):
        return "Phone_Number"
    if re.search(r"\b(thank you|terms|computer generated|authorized signatory|no signature required)\b", tl):
        return "Footer_Note"
    if re.search(r"\b(ifsc|swift|iban|routing|a/c|account\s*no|bank)\b", tl):
        return "Bank_Details"
    if re.search(r"\b(tax invoice|commercial invoice|proforma|credit note|debit note|rechnung|facture|factuur|factura)\b", tl):
        return "Document_Type"
    if re.search(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", t):
        return "GSTIN"

    return ask_ollama_for_header(t)


def smart_header_normalize(structured: dict, filename: str) -> dict:
    result = {"File_Name": filename}

    def _add(header: str, value):
        if not header:
            return
        if isinstance(value, list):
            val = ", ".join(_clean_value(v) for v in value if _clean_value(v))
        else:
            val = _clean_value(value)
        if not val:
            return
        if header in result and result[header] != val:
            if val not in result[header]:
                result[header] = f"{result[header]}; {val}"
        else:
            result[header] = val

    for key, val in structured.items():
        if key in INTERNAL_ONLY or key.startswith("Unnamed"):
            continue

        if key.startswith("TEXT_LINE_"):
            header = classify_plain_text(val)
            if header:
                _add(header, val)
            continue

        if key.startswith("Detected_GSTINs"):
            raw = ", ".join(val) if isinstance(val, list) else str(val)
            parts = [p.strip() for p in raw.split(",") if p.strip() and p.strip() != "-"]
            if len(parts) >= 1:
                _add("Vendor_GSTIN", parts[0])
            if len(parts) >= 2:
                _add("Customer_GSTIN", parts[1])
            continue

        if key.startswith("Detected_Emails"):
            _add("Email_Address", val)
            continue

        if key.startswith("Detected_Dates"):
            raw = ", ".join(val) if isinstance(val, list) else str(val)
            parts = [p.strip() for p in raw.split(",") if p.strip() and p.strip() != "-"]
            if len(parts) >= 1 and "Invoice_Date" not in result:
                _add("Invoice_Date", parts[0])
            if len(parts) >= 2 and "Due_Date" not in result:
                _add("Due_Date", parts[1])
            continue

        k_low = key.lower().strip()
        header = LABEL_ALIASES.get(k_low)
        if not header:
            header = re.sub(r"[^a-zA-Z0-9]+", "_", key).strip("_").title()
        _add(header, val)

    return result


def wait_until_ready(file_path: Path, timeout: int = 10) -> bool:
    last_size = -1
    for _ in range(timeout * 2):
        if not file_path.exists():
            return False
        size = file_path.stat().st_size
        if size > 0 and size == last_size:
            return True
        last_size = size
        time.sleep(0.5)
    return True


def get_email_batch_key(filename: str, fallback_stamp: str) -> str:
    m = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})_\d+_([^_]+)_", filename)
    if m:
        return f"{m.group(1)}_{m.group(2)}"
    return fallback_stamp


def extract_any_format(file_path: Path):
    structured = extract_everything(file_path)
    stem = file_path.stem
    json_path = str(Path(OUTPUT_DIR) / f"{stem}.json")
    excel_path = str(Path(OUTPUT_DIR) / f"{stem}.xlsx")

    with open(json_path, "w", encoding="utf-8") as jf:
        json.dump(structured, jf, indent=2, ensure_ascii=False)

    return structured, json_path, excel_path


def cleanup_temp_outputs(*paths):
    for p in paths:
        try:
            Path(p).unlink(missing_ok=True)
        except Exception:
            pass


def process_invoice(file_path: Path):
    if file_path.name.lower().endswith(".meta.json"):
        return
    if file_path.suffix.lower() not in SUPPORTED_EXTS or not file_path.exists():
        return
    if not wait_until_ready(file_path):
        return

    print(f"[AUTO] Detected: {file_path.name}")
    try:
        file_hash = _sha256_path(file_path)
    except OSError:
        file_hash = ""

    try:
        now = datetime.now()
        uploaded_at_str = now.strftime("%Y-%m-%d %H:%M:%S")
        batch_stamp = now.strftime("%Y-%m-%d_%H-%M-%S")

        structured, json_path, excel_path = extract_any_format(file_path)
        structured = fix_structured_totals(structured, file_path)
        structured["Uploaded_At"] = uploaded_at_str

        db_status = push_to_all_databases(structured, filename=file_path.name)
        status_values = [str(v) for v in db_status.values()]
        was_saved = any(v.startswith("Saved") for v in status_values)
        is_duplicate = (not was_saved) and any("Duplicate" in v for v in status_values)

        if is_duplicate:
            cleanup_temp_outputs(json_path, excel_path)
            shutil.move(str(file_path), str(SKIPPED_DIR / file_path.name))
            _update_upload_attempt_status(file_path.name, "Duplicate", file_hash=file_hash)
            print(f"[AUTO] Skipped duplicate (no Excel created): {file_path.name} | DB: {db_status}")
            return

        with open(json_path, "w", encoding="utf-8") as jf:
            json.dump(structured, jf, indent=2, ensure_ascii=False)

        clean_row = smart_header_normalize(structured, file_path.name)
        batch_df = pd.DataFrame([clean_row]).fillna("-")
        batch_df.to_excel(excel_path, index=False)

        batch_key = get_email_batch_key(file_path.name, batch_stamp)
        batch_path = Path(BATCH_DIR) / f"auto_batch_{batch_key}.xlsx"

        if batch_path.exists():
            existing_df = pd.read_excel(batch_path).fillna("-")
            combined_df = pd.concat([existing_df, batch_df], ignore_index=True).fillna("-")
            if "Invoice_Number" in combined_df.columns:
                combined_df = combined_df.drop_duplicates(
                    subset=["File_Name", "Invoice_Number"], keep="last"
                )
            else:
                combined_df = combined_df.drop_duplicates(
                    subset=["File_Name"], keep="last"
                )
            combined_df.to_excel(batch_path, index=False)
        else:
            batch_df.to_excel(batch_path, index=False)

        rebuild_master_excel()

        shutil.move(str(file_path), str(PROCESSED_DIR / file_path.name))
        _update_upload_attempt_status(file_path.name, "Uploaded", file_hash=file_hash)
        print(f"[AUTO] Done: {file_path.name} | Batch: {batch_path.name} | DB: {db_status}")

    except PDFPasswordIncorrect:
        try:
            shutil.move(str(file_path), str(NEEDS_PWD_DIR / file_path.name))
        except Exception:
            pass
        _update_upload_attempt_status(file_path.name, "Failed", failure_reason="Password-protected PDF")
        print(f"[AUTO] Moved to needs_password/: {file_path.name}")

    except Exception as exc:
        err_name = type(exc).__name__
        if "Password" in err_name or "encrypted" in str(exc).lower():
            try:
                shutil.move(str(file_path), str(NEEDS_PWD_DIR / file_path.name))
            except Exception:
                pass
            _update_upload_attempt_status(file_path.name, "Failed", failure_reason="Password-protected / encrypted file")
            print(f"[AUTO] Moved to needs_password/: {file_path.name}")
        else:
            print(f"[AUTO] Error on {file_path.name}: {exc}")
            try:
                shutil.move(str(file_path), str(FAILED_DIR / file_path.name))
            except Exception:
                pass
            _update_upload_attempt_status(file_path.name, "Failed", failure_reason=str(exc)[:300])


class InvoiceHandler(FileSystemEventHandler):
    def on_created(self, event):
        if not event.is_directory:
            process_invoice(Path(event.src_path))

    def on_moved(self, event):
        if not event.is_directory:
            process_invoice(Path(event.dest_path))


if __name__ == "__main__":
    for existing in sorted(WATCH_DIR.iterdir()):
        if existing.is_file() and existing.suffix.lower() in SUPPORTED_EXTS:
            process_invoice(existing)

    observer = Observer()
    observer.schedule(InvoiceHandler(), str(WATCH_DIR), recursive=False)
    observer.start()
    print(f"[AUTO] Watching '{WATCH_DIR.resolve()}' for ALL formats... Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()