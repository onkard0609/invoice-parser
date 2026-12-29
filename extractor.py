import re
import json
import email
from email import policy
from pathlib import Path
from typing import Dict, List, Any
import pandas as pd
import pdfplumber

# Lazy-load EasyOCR readers per script group so startup stays fast
_EASYOCR_READERS: Dict[str, Any] = {}


def get_easyocr_reader(lang_group: str = "latin"):
    """
    EasyOCR cannot mix certain scripts (e.g., ja and hi/mr) in one Reader.
    Supported groups: 'latin' (en, de, es, fr), 'ja' (ja, en), 'devanagari' (mr, hi, en).
    """
    if lang_group not in _EASYOCR_READERS:
        import easyocr
        if lang_group == "ja":
            langs = ["ja", "en"]
        elif lang_group == "devanagari":
            langs = ["mr", "hi", "en"]
        else:
            langs = ["en", "de", "es", "fr"]
        _EASYOCR_READERS[lang_group] = easyocr.Reader(langs, gpu=False)
    return _EASYOCR_READERS[lang_group]


def _detect_lang_group_from_name(file_name: str) -> str:
    lower = file_name.lower()
    if any(k in lower for k in ("japanese", "japan", "請求書", "_ja_", "-ja-")) or re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", file_name):
        return "ja"
    if any(k in lower for k in ("marathi", "hindi", "devanagari", "_mr_", "_hi_")) or re.search(r"[\u0900-\u097f]", file_name):
        return "devanagari"
    return "latin"


IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".webp",
    ".bmp", ".tif", ".tiff", ".gif", ".heic", ".avif",
}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".log", ".rtf",
    ".json", ".xml", ".html", ".htm", ".eml",
}
SPREADSHEET_EXTS = {".xlsx", ".xls", ".xlsm", ".ods"}
DELIMITED_EXTS = {".csv", ".tsv"}
WORD_EXTS = {".docx", ".doc"}
SUPPORTED_EXTS = {".pdf"} | IMAGE_EXTS | TEXT_EXTS | SPREADSHEET_EXTS | DELIMITED_EXTS | WORD_EXTS

GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z\d]{1}Z[A-Z\d]{1}\b", re.IGNORECASE)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
DATE_RE = re.compile(
    r"\b(?:(?:0?[1-9]|[12]\d|3[01])[-/\.](?:0?[1-9]|1[0-2])[-/\.](?:19|20)?\d{2}|"
    r"(?:19|20)\d{2}[-/\.](?:0?[1-9]|1[0-2])[-/\.](?:0?[1-9]|[12]\d|3[01])|"
    r"(?:19|20)\d{2}年\d{1,2}月\d{1,2}日|"
    r"(?:0?[1-9]|[12]\d|3[01])[-\s](?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[-\s,]*(?:19|20)?\d{2}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(?:0?[1-9]|[12]\d|3[01]),?\s+(?:19|20)?\d{2})\b",
    re.IGNORECASE,
)

# Split multiple key-value pairs on the same line (pipes, tabs, or 2+ spaces)
MULTI_KV_SPLIT_RE = re.compile(r"\s*\|\s*|\s{2,}|\t+")

# Unicode-safe Label: Value (supports standard ':' and full-width '：')
KV_COLON_RE = re.compile(r"^([^\s:：|][^\n:：|]{0,40}?)\s*[:：]\s*(.+)$")

# Unicode-safe Label + Amount (supports currency symbol before OR after the number)
CURRENCY_TOKEN = r"(?:₹|INR|USD|EUR|GBP|JPY|CHF|CAD|AUD|AED|SAR|SGD|\$|€|£|¥)"
TRAILING_AMOUNT_RE = re.compile(
    rf"^([^\n|]{{1,45}}?)\s*[\|:：]?\s*"
    rf"(?:{CURRENCY_TOKEN}\s*)?"
    rf"(\d{{1,3}}(?:[.,]\d{{2,3}})*(?:[.,]\d{{2}})?|\d+(?:[.,]\d{{2}})?)"
    rf"(?:\s*{CURRENCY_TOKEN})?\s*$",
    re.IGNORECASE,
)

# Normalize common multilingual labels to consistent Excel column names
CANONICAL_MAP = {
    # Invoice Number
    "invoice_no": "Invoice_No",
    "invoice_number": "Invoice_No",
    "rechnungs_nr": "Invoice_No",
    "rechnungsnummer": "Invoice_No",
    "no_factura": "Invoice_No",
    "n_facture": "Invoice_No",
    "n_d_avoir": "Invoice_No",
    "請求書番号": "Invoice_No",
    "बीजक_क्रमांक": "Invoice_No",
    "चलन_क्रमांक": "Invoice_No",
    "चालान_संख्या": "Invoice_No",
    # Invoice Date
    "invoice_date": "Invoice_Date",
    "date": "Invoice_Date",
    "datum": "Invoice_Date",
    "rechnungsdatum": "Invoice_Date",
    "fecha": "Invoice_Date",
    "発行日": "Invoice_Date",
    "दिनांक": "Invoice_Date",
    # Due Date
    "due_date": "Due_Date",
    "fällig_am": "Due_Date",
    "echéance": "Due_Date",
    "échéance": "Due_Date",
    "お支払期限": "Due_Date",
    # Subtotal
    "subtotal": "Subtotal",
    "sub_total": "Subtotal",
    "nettobetrag": "Subtotal",
    "zwischensumme": "Subtotal",
    "montant_ht": "Subtotal",
    "total_ht": "Subtotal",
    "sous_total": "Subtotal",
    "小計_税抜": "Subtotal",
    "小計": "Subtotal",
    "उप_योग": "Subtotal",
    # Tax
    "tax": "Tax_Amount",
    "gst": "Tax_Amount",
    "gst_18": "Tax_Amount",
    "igst": "Tax_Amount",
    "mwst_19": "Tax_Amount",
    "mwst": "Tax_Amount",
    "umsatzsteuer_19": "Tax_Amount",
    "tva": "Tax_Amount",
    "tva_20": "Tax_Amount",
    "iva": "Tax_Amount",
    "iva_21": "Tax_Amount",
    "消費税_10": "Tax_Amount",
    "消費税": "Tax_Amount",
    # Total
    "total": "Total_Amount",
    "total_amount": "Total_Amount",
    "grand_total": "Total_Amount",
    "gesamtbetrag": "Total_Amount",
    "total_ttc": "Total_Amount",
    "total_a_pagar": "Total_Amount",
    "合計金額_jpy": "Total_Amount",
    "合計金額": "Total_Amount",
    "ご請求金額_税込": "Total_Amount",
    "एकूण_रक्कम": "Total_Amount",
    "कुल_राशि": "Total_Amount",
}


def _clean_header(raw_key: str) -> str:
    """Preserve Unicode letters/digits + Devanagari combining marks and map known labels."""
    key = re.sub(r"[\*`_]+", "", str(raw_key)).strip(" :：|-_.")
    cleaned = re.sub(r"[^\w\u0900-\u097f]+", "_", key, flags=re.UNICODE).strip("_")
    if not cleaned:
        return "Field"
    return CANONICAL_MAP.get(cleaned.lower(), cleaned)


def _add_kv(result: Dict[str, Any], raw_key: str, raw_val: str):
    key = _clean_header(raw_key)
    val = re.sub(r"[\*`]+", "", str(raw_val)).strip()
    if not val:
        return
    if key not in result or result[key] in ("", "-"):
        result[key] = val
    elif val not in str(result[key]):
        idx = 2
        while f"{key}_{idx}" in result:
            idx += 1
        result[f"{key}_{idx}"] = val


def _read_text_with_fallback(file_path: Path) -> str:
    for enc in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            return file_path.read_text(encoding=enc)
        except Exception:
            continue
    return file_path.read_text(encoding="utf-8", errors="ignore")


def _strip_html(html_text: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<br\s*/?>|</p>|</tr>|</li>|</div>|</h\d>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[ \t]+", " ", text)


def _extract_easyocr_text(item) -> str:
    """Safely handle EasyOCR returning 2-tuples (bbox, text) or 3-tuples (bbox, text, conf)."""
    if isinstance(item, (list, tuple)) and len(item) >= 2:
        return str(item[1]).strip()
    return str(item).strip()


def _is_pure_number(text: str) -> bool:
    stripped = re.sub(r"[\s.,\-₹€£¥$]", "", text)
    return stripped.isdigit()


def extract_all_lines(file_path: Path) -> List[str]:
    """Extract every word/line/table row from any supported file format offline."""
    ext = file_path.suffix.lower()
    lines: List[str] = []
    lang_group = _detect_lang_group_from_name(file_path.name)

    if ext == ".pdf":
        with pdfplumber.open(str(file_path)) as pdf:
            for page in pdf.pages:
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    for ln in page_text.splitlines():
                        if ln.strip():
                            lines.append(ln.strip())
                else:
                    import numpy as np
                    img = page.to_image(resolution=250).original
                    reader = get_easyocr_reader(lang_group)
                    for item in reader.readtext(np.array(img), detail=1, paragraph=True):
                        text = _extract_easyocr_text(item)
                        if text:
                            lines.append(text)

                tables = page.extract_tables() or []
                for t in tables:
                    for row in t:
                        cells = [str(c).replace("\n", " ").strip() for c in row if c and str(c).strip()]
                        if cells:
                            joined = " | ".join(cells)
                            if joined not in lines:
                                lines.append(joined)

    elif ext in IMAGE_EXTS:
        reader = get_easyocr_reader(lang_group)
        results = reader.readtext(str(file_path), detail=1, paragraph=True)
        for item in results:
            text = _extract_easyocr_text(item)
            if text:
                lines.append(text)

    elif ext == ".docx":
        import docx
        d = docx.Document(str(file_path))
        for sec in d.sections:
            for p in sec.header.paragraphs:
                if p.text.strip():
                    lines.append(p.text.strip())
        for p in d.paragraphs:
            if p.text.strip():
                lines.append(p.text.strip())
        for table in d.tables:
            for row in table.rows:
                cells = [c.text.replace("\n", " ").strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
        for sec in d.sections:
            for p in sec.footer.paragraphs:
                if p.text.strip():
                    lines.append(p.text.strip())

    elif ext == ".doc":
        raw = file_path.read_text(encoding="latin-1", errors="ignore")
        lines = [ln.strip() for ln in re.findall(r"[ -~]{3,}", raw) if ln.strip()]

    elif ext in SPREADSHEET_EXTS:
        sheets = pd.read_excel(file_path, sheet_name=None)
        for sheet_name, df in sheets.items():
            lines.append(f"[SHEET] {sheet_name}")
            df = df.fillna("")
            lines.append(" | ".join(map(str, df.columns)))
            for row in df.values:
                vals = [str(v).strip() for v in row if str(v).strip()]
                if vals:
                    lines.append(" | ".join(vals))

    elif ext in DELIMITED_EXTS:
        sep = "\t" if ext == ".tsv" else ","
        df = pd.read_csv(file_path, sep=sep).fillna("")
        lines.append(" | ".join(map(str, df.columns)))
        for row in df.values:
            vals = [str(v).strip() for v in row if str(v).strip()]
            if vals:
                lines.append(" | ".join(vals))

    elif ext in {".html", ".htm", ".xml"}:
        text = _strip_html(_read_text_with_fallback(file_path))
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    elif ext == ".json":
        raw = _read_text_with_fallback(file_path)
        try:
            obj = json.loads(raw)
            formatted = json.dumps(obj, indent=2, ensure_ascii=False)
            lines = [ln.strip() for ln in formatted.splitlines() if ln.strip()]
        except Exception:
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    elif ext == ".eml":
        msg = email.message_from_bytes(file_path.read_bytes(), policy=policy.default)
        for hdr in ("From", "To", "Subject", "Date"):
            if msg.get(hdr):
                lines.append(f"{hdr}: {msg.get(hdr)}")
        body = msg.get_body(preferencelist=("plain", "html"))
        if body:
            content = body.get_content()
            if body.get_content_type() == "text/html":
                content = _strip_html(content)
            for ln in content.splitlines():
                if ln.strip():
                    lines.append(ln.strip())

    else:
        raw = _read_text_with_fallback(file_path)
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    return lines


def _parse_lines_to_record(lines: List[str], file_name: str) -> Dict[str, Any]:
    full_text = "\n".join(lines)
    words = full_text.split()

    result: Dict[str, Any] = {
        "PDF_File": file_name,
        "Line_Count": len(lines),
        "Word_Count": len(words),
        "Detected_GSTINs": ", ".join(sorted(set(GSTIN_RE.findall(full_text)))) or "-",
        "Detected_Emails": ", ".join(sorted(set(EMAIL_RE.findall(full_text)))) or "-",
        "Detected_Dates": ", ".join(list(dict.fromkeys(DATE_RE.findall(full_text)))) or "-",
    }

    text_line_idx = 1
    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln or re.match(r"^\|[\s\-:|]+\|$", ln):
            continue

        # 1. Dynamic 2-column table row: | Any Field | Any Value |
        if ln.startswith("|") and ln.endswith("|"):
            cells = [re.sub(r"[\*`]+", "", c).strip() for c in ln.strip("|").split("|")]
            if len(cells) == 2 and cells[0] and cells[1] and not _is_pure_number(cells[0]):
                _add_kv(result, cells[0], cells[1])
                continue

        # 2. Dynamic multilingual 'Any Label: Any Value'
        segments = [s.strip() for s in MULTI_KV_SPLIT_RE.split(ln) if s.strip()]
        matched_any_kv = False
        unmatched_segments = []

        for seg in segments:
            m = KV_COLON_RE.match(seg)
            if m:
                k, v = m.group(1).strip(), m.group(2).strip()
                if (
                    k
                    and v
                    and not _is_pure_number(k)
                    and not v.startswith("//")
                    and not re.match(r"^\d{2}$", v)
                ):
                    _add_kv(result, k, v)
                    matched_any_kv = True
                    continue
            unmatched_segments.append(seg)

        if matched_any_kv:
            if unmatched_segments:
                result[f"TEXT_LINE_{text_line_idx}"] = " | ".join(unmatched_segments)
                text_line_idx += 1
            continue

        # 3. Dynamic multilingual 'Any Label  Amount' (currency symbol before OR after number)
        m_amt = TRAILING_AMOUNT_RE.match(ln)
        if m_amt:
            label_part = m_amt.group(1).strip(" |:：-₹€£¥$")
            amount_part = m_amt.group(2).strip()
            if (
                label_part
                and not _is_pure_number(label_part)
                and len(label_part.split()) <= 6
                and not DATE_RE.search(label_part)
            ):
                _add_kv(result, label_part, amount_part)
                continue

        # 4. Everything else -> preserve intact as TEXT_LINE_N
        result[f"TEXT_LINE_{text_line_idx}"] = ln
        text_line_idx += 1

    result["Raw_Text"] = full_text
    return result


def _apply_ollama_extraction(result: Dict[str, Any], full_text: str) -> Dict[str, Any]:
    """Use local Ollama to cleanly populate structured fields, keeping Raw_Text & regex fallback."""
    if not full_text.strip():
        return result
    try:
        from llm_adapter import extract_invoice_json_offline
        llm_data = extract_invoice_json_offline(full_text)
        if not isinstance(llm_data, dict):
            return result

        for key, val in llm_data.items():
            if key == "Line_Items":
                if isinstance(val, list) and val:
                    result["Line_Items_Count"] = len(val)
                    result["Line_Items_JSON"] = json.dumps(val, ensure_ascii=False)
                continue
            if val is not None and str(val).strip() not in ("", "null", "None"):
                result[key] = str(val).strip()

        result["Extraction_Engine"] = "Ollama (qwen2.5:3b)"
    except Exception as e:
        print(f"[LLM] Ollama skipped, using regex fallback: {e}")
        result["Extraction_Engine"] = "Regex Fallback"
    return result


def extract_everything(file_path: Path) -> Dict[str, Any]:
    lines = extract_all_lines(file_path)
    result = _parse_lines_to_record(lines, file_path.name)
    return _apply_ollama_extraction(result, result.get("Raw_Text", ""))


def hybrid_extract(blocks, pdf_name: str = "", use_llm: bool = False, **kwargs) -> Dict[str, Any]:
    """Compatibility wrapper for app.py and Django views."""
    lines: List[str] = []
    for b in blocks:
        raw_val = b.get("text", "") if isinstance(b, dict) else b
        parts = [str(x) for x in raw_val] if isinstance(raw_val, list) else str(raw_val).splitlines()
        for ln in parts:
            cl = ln.strip()
            if cl:
                lines.append(cl)
    result = _parse_lines_to_record(lines, pdf_name)
    return _apply_ollama_extraction(result, result.get("Raw_Text", ""))