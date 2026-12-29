import io
import os
import re
import json
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
import pandas as pd
from django.conf import settings
from django.shortcuts import render, redirect
from django.http import FileResponse, Http404, HttpResponse
from django.views.decorators.http import require_POST
from app import parse_pdf
from db_exporter import push_to_all_databases

OUTPUT_DIR = "output"
BATCH_DIR = os.path.join(OUTPUT_DIR, "batches")


def _clean_timestamp(raw_ts: str) -> str:
    """Convert ISO/UTC strings like '2026-12-21T07:44:12.116572' to 'YYYY-MM-DD HH:MM:SS'."""
    if not raw_ts:
        return "—"
    s = str(raw_ts).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return s.replace("T", " ").split(".")[0]


def _extract_email_batch_key(filename: str, fallback_ts: str) -> str:
    """
    Match email_fetcher filenames like:
    '2026-12-23_10-24-54_005_onkard0609_invoice.pdf' -> '2026-12-23_10-24-54_onkard0609'
    Falls back to upload minute ('YYYY-MM-DD_HH-MM') for manual uploads.
    """
    m = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})_\d+_([^_]+)_", str(filename or ""))
    if m:
        return f"{m.group(1)}_{m.group(2)}"
    return fallback_ts[:16].replace(" ", "_").replace(":", "-") if fallback_ts != "—" else "Unknown"


def get_sqlite_rows():
    """Group exported_invoices rows by email batch key (or minute fallback)."""
    db_path = Path(settings.BASE_DIR) / "db.sqlite3"
    if not db_path.exists():
        return []

    grouped = {}
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='exported_invoices'")
        if not cur.fetchone():
            conn.close()
            return []

        cur.execute("SELECT * FROM exported_invoices ORDER BY rowid DESC")
        for r in cur.fetchall():
            d = dict(r)
            raw_ts = d.get("created_at") or d.get("uploaded_at") or d.get("invoice_date") or ""
            clean_ts = _clean_timestamp(raw_ts)
            fname = d.get("filename") or d.get("pdf_file") or d.get("PDF_File") or ""

            batch_key = _extract_email_batch_key(fname, clean_ts)
            if batch_key not in grouped:
                grouped[batch_key] = {
                    "file_name": f"sqlite_batch_{batch_key}",
                    "batch_key": batch_key,
                    "created_at": clean_ts,
                    "count": 0,
                }
            grouped[batch_key]["count"] += 1
        conn.close()
    except Exception:
        return []

    return sorted(grouped.values(), key=lambda x: x["created_at"], reverse=True)


def get_mysql_rows():
    """Fetch exported_invoices rows from MySQL and group them by email batch key."""
    user = os.getenv("MYSQL_USER")
    password = os.getenv("MYSQL_PASSWORD")
    if not (user and password):
        return []

    grouped = {}
    try:
        import pymysql

        conn = pymysql.connect(
            host=os.getenv("MYSQL_HOST", "localhost"),
            port=int(os.getenv("MYSQL_PORT", "3306")),
            user=user,
            password=password,
            database=os.getenv("MYSQL_DATABASE", "invoice_ai"),
            cursorclass=pymysql.cursors.DictCursor,
        )
        with conn.cursor() as cur:
            cur.execute("SHOW TABLES LIKE 'exported_invoices'")
            if not cur.fetchone():
                conn.close()
                return []

            cur.execute("SELECT * FROM exported_invoices")
            for d in cur.fetchall():
                raw_ts = d.get("created_at") or d.get("uploaded_at") or d.get("invoice_date") or ""
                clean_ts = _clean_timestamp(raw_ts)
                fname = d.get("filename") or d.get("pdf_file") or d.get("PDF_File") or ""

                batch_key = _extract_email_batch_key(fname, clean_ts)
                if batch_key not in grouped:
                    grouped[batch_key] = {
                        "file_name": f"mysql_batch_{batch_key}",
                        "batch_key": batch_key,
                        "created_at": clean_ts,
                        "count": 0,
                    }
                grouped[batch_key]["count"] += 1
        conn.close()
    except Exception:
        return []

    return sorted(grouped.values(), key=lambda x: x["created_at"], reverse=True)


def calculate_accuracy(structured: dict) -> float:
    ignore_keys = {"PDF_File", "Blocks", "Detected_GSTINs", "Detected_Dates", "Invoice_Type", "Language", "Uploaded_At"}
    clean_fields = 0
    fallback_lines = 0

    for k, v in structured.items():
        if k in ignore_keys or v in (None, "", []):
            continue
        if k.startswith("TEXT_LINE"):
            fallback_lines += 1
        else:
            clean_fields += 1

    total_lines = clean_fields + fallback_lines
    structure_score = (clean_fields / total_lines * 60.0) if total_lines > 0 else 0.0

    checklist_hits = 0
    keys_lower = [k.lower() for k in structured.keys()]
    if any(any(w in k for w in ["invoice_no", "invoice no", "credit note", "bill no"]) for k in keys_lower):
        checklist_hits += 1
    if structured.get("Detected_Dates"):
        checklist_hits += 1
    if structured.get("Detected_GSTINs"):
        checklist_hits += 1
    if any(any(w in k for w in ["total", "amount", "payable"]) for k in keys_lower):
        checklist_hits += 1

    checklist_score = (checklist_hits / 4.0) * 40.0
    return round(structure_score + checklist_score, 1)


def ensure_pdf_file_first(df: pd.DataFrame, fallback_name: str = "") -> pd.DataFrame:
    if "PDF_File" not in df.columns:
        df.insert(0, "PDF_File", fallback_name)
    else:
        if fallback_name:
            df["PDF_File"] = df["PDF_File"].replace("", fallback_name).fillna(fallback_name)
        cols = ["PDF_File"] + [c for c in df.columns if c != "PDF_File"]
        df = df[cols]
    return df


def rebuild_master_excel():
    master_path = os.path.join(OUTPUT_DIR, "extracted_invoices.xlsx")
    dfs = []
    for fn in sorted(os.listdir(OUTPUT_DIR)):
        if fn.endswith(".xlsx") and fn != "extracted_invoices.xlsx":
            stem = os.path.splitext(fn)[0]
            json_path = os.path.join(OUTPUT_DIR, stem + ".json")
            pdf_name = stem + ".pdf"
            if os.path.exists(json_path):
                try:
                    with open(json_path, "r", encoding="utf-8") as jf:
                        pdf_name = json.load(jf).get("PDF_File", pdf_name)
                except Exception:
                    pass
            try:
                df_item = pd.read_excel(os.path.join(OUTPUT_DIR, fn)).fillna("-")
                df_item = ensure_pdf_file_first(df_item, pdf_name)
                dfs.append(df_item)
            except Exception:
                continue
    if dfs:
        merged = pd.concat(dfs, ignore_index=True).fillna("-")
        merged = ensure_pdf_file_first(merged)
        merged = merged.drop_duplicates(subset=["PDF_File"], keep="last")
        merged.to_excel(master_path, index=False)
    elif os.path.exists(master_path):
        os.remove(master_path)


def dashboard(request):
    role = request.get_signed_cookie("portal_role", default=None)
    if not role:
        return redirect("customer_login")
    if role not in ("super_user", "admin"):
        return redirect("customer_portal")
    
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    os.makedirs(BATCH_DIR, exist_ok=True)
    batch_results = []
    batch_combined_accuracy = None
    detailed_columns = []
    detailed_rows = []
    latest_batch_file = None
    error_msg = None

    if request.method == "POST" and request.FILES.getlist("pdf_files"):
        uploaded_files = request.FILES.getlist("pdf_files")
        combined_rows = []
        now = datetime.now()
        uploaded_at_str = now.strftime("%Y-%m-%d %H:%M:%S")
        batch_stamp = now.strftime("%Y-%m-%d_%H-%M-%S")

        for f in uploaded_files:
            try:
                with tempfile.TemporaryDirectory() as tmpdir:
                    temp_path = os.path.join(tmpdir, f.name)
                    with open(temp_path, "wb") as dest:
                        for chunk in f.chunks():
                            dest.write(chunk)

                    structured, json_path, excel_path = parse_pdf(temp_path, outdir=OUTPUT_DIR)
                    acc = calculate_accuracy(structured)

                    structured["Uploaded_At"] = uploaded_at_str
                    with open(json_path, "w", encoding="utf-8") as jf:
                        json.dump(structured, jf, indent=2, ensure_ascii=False)

                    df_single = pd.read_excel(excel_path).fillna("-")
                    df_single = ensure_pdf_file_first(df_single, f.name)
                    df_single["Uploaded_At"] = uploaded_at_str
                    df_single.to_excel(excel_path, index=False)
                    combined_rows.append(df_single)

                    db_status = push_to_all_databases(structured, filename=f.name)

                    batch_results.append({
                        "file_name": f.name,
                        "invoice_type": structured.get("Invoice_Type", "Standard Invoice"),
                        "language": structured.get("Language", "en"),
                        "invoice_no": structured.get("Invoice_No", "—"),
                        "total_amount": structured.get("Total_Amount", "—"),
                        "accuracy": acc,
                        "excel_file": os.path.basename(excel_path),
                        "db_status": db_status,
                    })
            except Exception as exc:
                error_msg = f"Error processing {f.name}: {exc}"

        if batch_results:
            batch_combined_accuracy = round(
                sum(r["accuracy"] for r in batch_results) / len(batch_results), 1
            )

        if combined_rows:
            batch_df = pd.concat(combined_rows, ignore_index=True).fillna("-")
            batch_df = ensure_pdf_file_first(batch_df)
            if "Blocks" in batch_df.columns:
                batch_df = batch_df.drop(columns=["Blocks"])

            latest_batch_file = f"batch_{batch_stamp}.xlsx"
            batch_path = os.path.join(BATCH_DIR, latest_batch_file)
            batch_df.to_excel(batch_path, index=False)

            detailed_columns = list(batch_df.columns)
            detailed_rows = batch_df.to_dict(orient="records")

    rebuild_master_excel()

    history_items = []
    json_files = sorted(
        [fn for fn in os.listdir(OUTPUT_DIR) if fn.endswith(".json")],
        key=lambda fn: os.path.getmtime(os.path.join(OUTPUT_DIR, fn)),
        reverse=True,
    )
    for fn in json_files:
        jpath = os.path.join(OUTPUT_DIR, fn)
        stem = os.path.splitext(fn)[0]
        try:
            with open(jpath, "r", encoding="utf-8") as jf:
                data = json.load(jf)
            xlsx_name = stem + ".xlsx"
            history_items.append({
                "stem": stem,
                "file_name": data.get("PDF_File", stem + ".pdf"),
                "invoice_type": data.get("Invoice_Type", "Standard Invoice"),
                "language": data.get("Language", "—"),
                "invoice_no": data.get("Invoice_No", "—"),
                "total_amount": data.get("Total_Amount", "—"),
                "uploaded_at": data.get("Uploaded_At", "—"),
                "accuracy": calculate_accuracy(data),
                "excel_file": xlsx_name if os.path.exists(os.path.join(OUTPUT_DIR, xlsx_name)) else "",
            })
        except Exception:
            continue

    master_columns = []
    master_rows = []
    master_file = os.path.join(OUTPUT_DIR, "extracted_invoices.xlsx")
    if os.path.exists(master_file):
        mdf = pd.read_excel(master_file).fillna("-")
        mdf = ensure_pdf_file_first(mdf)
        m_cols = [c for c in mdf.columns if c != "Blocks"]
        master_columns = m_cols
        master_rows = mdf[m_cols].to_dict(orient="records")

    batch_archives = []
    if os.path.exists(BATCH_DIR):
        batch_files = sorted(
            [fn for fn in os.listdir(BATCH_DIR) if fn.endswith(".xlsx")],
            key=lambda fn: os.path.getmtime(os.path.join(BATCH_DIR, fn)),
            reverse=True,
        )
        for fn in batch_files:
            bpath = os.path.join(BATCH_DIR, fn)
            try:
                bdf = pd.read_excel(bpath)
                row_count = len(bdf)
            except Exception:
                row_count = 0
            mtime = datetime.fromtimestamp(os.path.getmtime(bpath)).strftime("%Y-%m-%d %H:%M:%S")
            size_kb = round(os.path.getsize(bpath) / 1024, 1)
            batch_archives.append({
                "file_name": fn,
                "created_at": mtime,
                "invoice_count": row_count,
                "size_kb": size_kb,
            })

    sqlite_rows = get_sqlite_rows()
    mysql_rows = get_mysql_rows()

    return render(request, "index.html", {
        "batch_results": batch_results,
        "batch_combined_accuracy": batch_combined_accuracy,
        "detailed_columns": detailed_columns,
        "detailed_rows": detailed_rows,
        "latest_batch_file": latest_batch_file,
        "history_items": history_items,
        "master_columns": master_columns,
        "master_rows": master_rows,
        "batch_archives": batch_archives,
        "sqlite_rows": sqlite_rows,
        "mysql_rows": mysql_rows,
        "error_msg": error_msg,
    })


def delete_history_item(request, stem: str):
    if request.method == "POST":
        safe_stem = os.path.basename(stem)
        for ext in (".json", ".xlsx"):
            target = os.path.join(OUTPUT_DIR, safe_stem + ext)
            if os.path.exists(target):
                os.remove(target)
        rebuild_master_excel()
    return redirect("dashboard")


def clear_all_history(request):
    if request.method == "POST" and os.path.exists(OUTPUT_DIR):
        for fn in os.listdir(OUTPUT_DIR):
            if fn.endswith((".json", ".xlsx")):
                os.remove(os.path.join(OUTPUT_DIR, fn))
    return redirect("dashboard")


def download_file(request, filename: str):
    safe_name = os.path.basename(filename)
    file_path = os.path.join(OUTPUT_DIR, safe_name)
    if not os.path.exists(file_path):
        batch_path = os.path.join(BATCH_DIR, safe_name)
        if os.path.exists(batch_path):
            file_path = batch_path
        else:
            raise Http404("File not found")
    return FileResponse(open(file_path, "rb"), as_attachment=True, filename=safe_name)


@require_POST
def download_selected_excel(request):
    selected_files = request.POST.getlist("selected_files")
    if not selected_files:
        return HttpResponse("No invoices selected.", status=400)

    dfs = []
    for name in selected_files:
        safe_stem = os.path.splitext(os.path.basename(name))[0]
        xlsx_path = os.path.join(OUTPUT_DIR, f"{safe_stem}.xlsx")
        json_path = os.path.join(OUTPUT_DIR, f"{safe_stem}.json")
        pdf_name = f"{safe_stem}.pdf"

        if os.path.exists(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as jf:
                    pdf_name = json.load(jf).get("PDF_File", pdf_name)
            except Exception:
                pass

        if os.path.exists(xlsx_path):
            try:
                df_item = pd.read_excel(xlsx_path).fillna("-")
                df_item = ensure_pdf_file_first(df_item, pdf_name)
                if "Blocks" in df_item.columns:
                    df_item = df_item.drop(columns=["Blocks"])
                dfs.append(df_item)
            except Exception:
                continue

    if not dfs:
        return HttpResponse("No matching extracted data found.", status=404)

    df = pd.concat(dfs, ignore_index=True).fillna("-")
    df = ensure_pdf_file_first(df)

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Selected Invoices")
    buffer.seek(0)

    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="selected_invoices.xlsx"'
    return response


@require_POST
def delete_batch_file(request, filename: str):
    safe_name = os.path.basename(filename)
    if safe_name.endswith(".xlsx"):
        target = os.path.join(BATCH_DIR, safe_name)
        if os.path.exists(target):
            os.remove(target)
    return redirect("dashboard")


@require_POST
def delete_sqlite_batch(request, batch_key: str):
    """Delete all rows in exported_invoices belonging to the clicked email/minute batch."""
    db_path = Path(settings.BASE_DIR) / "db.sqlite3"
    if not db_path.exists():
        return redirect("dashboard")

    m_email = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})_(.+)$", batch_key)
    try:
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='exported_invoices'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(exported_invoices)")
            cols = {row[1] for row in cur.fetchall()}
            fn_col = next((c for c in ("filename", "pdf_file", "PDF_File") if c in cols), None)
            ts_col = next((c for c in ("created_at", "uploaded_at", "invoice_date") if c in cols), None)

            if m_email and fn_col:
                ts_prefix, sender = m_email.group(1), m_email.group(2)
                cur.execute(
                    f'DELETE FROM exported_invoices WHERE "{fn_col}" LIKE ?',
                    (f"{ts_prefix}_%_{sender}_%",),
                )
                conn.commit()
            elif ts_col:
                parts = batch_key.split("_")
                if len(parts) == 2:
                    date_part, time_part = parts[0], parts[1].replace("-", ":")
                    prefix_space = f"{date_part} {time_part}"
                    prefix_iso = f"{date_part}T{time_part}"
                else:
                    prefix_space = batch_key.replace("_", " ").replace("-", ":")
                    prefix_iso = prefix_space
                cur.execute(
                    f'DELETE FROM exported_invoices WHERE "{ts_col}" LIKE ? OR "{ts_col}" LIKE ?',
                    (f"{prefix_space}%", f"{prefix_iso}%"),
                )
                conn.commit()
        conn.close()
    except Exception:
        pass

    return redirect("dashboard")


@require_POST
def delete_mysql_batch(request, batch_key: str):
    """Delete all rows in MySQL exported_invoices belonging to the clicked email/minute batch."""
    user = os.getenv("MYSQL_USER")
    password = os.getenv("MYSQL_PASSWORD")
    if not (user and password):
        return redirect("dashboard")

    m_email = re.match(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})_(.+)$", batch_key)
    try:
        import pymysql

        conn = pymysql.connect(
            host=os.getenv("MYSQL_HOST", "localhost"),
            port=int(os.getenv("MYSQL_PORT", "3306")),
            user=user,
            password=password,
            database=os.getenv("MYSQL_DATABASE", "invoice_ai"),
        )
        with conn.cursor() as cur:
            cur.execute("SHOW TABLES LIKE 'exported_invoices'")
            if cur.fetchone():
                cur.execute("DESCRIBE exported_invoices")
                cols = {row[0] for row in cur.fetchall()}
                fn_col = next((c for c in ("filename", "pdf_file", "PDF_File") if c in cols), None)
                ts_col = next((c for c in ("created_at", "uploaded_at", "invoice_date") if c in cols), None)

                if m_email and fn_col:
                    ts_prefix, sender = m_email.group(1), m_email.group(2)
                    cur.execute(
                        f"DELETE FROM exported_invoices WHERE `{fn_col}` LIKE %s",
                        (f"{ts_prefix}_%_{sender}_%",),
                    )
                    conn.commit()
                elif ts_col:
                    parts = batch_key.split("_")
                    if len(parts) == 2:
                        date_part, time_part = parts[0], parts[1].replace("-", ":")
                        prefix_space = f"{date_part} {time_part}"
                        prefix_iso = f"{date_part}T{time_part}"
                    else:
                        prefix_space = batch_key.replace("_", " ").replace("-", ":")
                        prefix_iso = prefix_space
                    cur.execute(
                        f"DELETE FROM exported_invoices WHERE `{ts_col}` LIKE %s OR `{ts_col}` LIKE %s",
                        (f"{prefix_space}%", f"{prefix_iso}%"),
                    )
                    conn.commit()
        conn.close()
    except Exception:
        pass

    return redirect("dashboard")