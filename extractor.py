import ast
import re
from typing import Dict, List, Any
from langdetect import detect, DetectorFactory

DetectorFactory.seed = 0

ILLEGAL_EXCEL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]{1}[A-Z\d]{1}Z[A-Z\d]{1}\b", re.IGNORECASE)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
DATE_RE = re.compile(
    r"\b(?:(?:0?[1-9]|[12]\d|3[01])[-/\.](?:0?[1-9]|1[0-2])[-/\.](?:19|20)?\d{2}|(?:19|20)\d{2}[-/\.](?:0?[1-9]|1[0-2])[-/\.](?:0?[1-9]|[12]\d|3[01])|(?:0?[1-9]|[12]\d|3[01])[-\s](?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[-\s,]*(?:19|20)?\d{2})\b",
    re.IGNORECASE,
)
# Matches both US/Indian (1,03,840.00 / 1,180.00) and European (362,95 / 1.234,56) decimals
AMOUNT_NUM_RE = re.compile(r"\d{1,3}(?:[.,]\d{2,3})*[.,]\d{2}(?!\d)|\d+[.,]\d{2}(?!\d)")
MULTI_SPACE_SPLIT_RE = re.compile(r"\s{2,}|\t+")

INV_FALLBACK_PATTERNS = [
    re.compile(r"\b(?:invoice|inv|bill|receipt|memo|note|challan|facture|rechnung|factura)\s*(?:no\.?|number|num|#|nr\.?)\s*[:#\-]?\s*([A-Za-z0-9][A-Za-z0-9/\-_]{1,28})", re.IGNORECASE),
    re.compile(r"\b([A-Z0-9]{1,6}[-/][A-Z0-9]{2,10}[-/][A-Z0-9]{1,10}(?:[-/][A-Z0-9]{1,8})?)\b"),
    re.compile(r"\b(\d{4}/[A-Za-z0-9]+/\d+(?:[-/]\d+)?)\b"),
    re.compile(r"\b(?:INV|PFI|PRO|BILL|EX|TAX|CM|CN|DN|REC|REF|EST|QTN|FAC|RECH|DOC)[-/][A-Z0-9]{2,14}(?:[-/][A-Z0-9]{1,14})*\b", re.IGNORECASE),
    re.compile(r"\b(\d{2,4}[-/]\d{2,10}(?:[-/]\d{1,6})?)\b"),
]

COMPANY_HINT_RE = re.compile(
    r"\b(?:private limited|pvt\.?\s*ltd\.?|limited|ltd\.?|llp|inc\.?|corp\.?|company|co\.|gmbh|sarl|s\.?r\.?l\.?|s\.?l\.?|solutions?|consultancy|technologies|services|enterprises|infocom|workspace|comercial)\b",
    re.IGNORECASE,
)
TITLE_SKIP_RE = re.compile(
    r"^(?:tax invoice|proforma invoice|performa invoice|invoice|credit note|debit note|fattura|facture|rechnung|factura|original for recipient|duplicate for supplier|triplicate|page \d+)",
    re.IGNORECASE,
)
TRAILING_TITLE_RE = re.compile(
    r"\s+(?:FATTURA|FACTURE|RECHNUNG|FACTURA|TAX INVOICE|PROFORMA INVOICE|CREDIT MEMO|COMMERCIAL INVOICE|STATEMENT OF FEES|Name\s*:.*|Invoice\s*No.*|Dated.*|Date.*|Phone.*|Email.*)$",
    re.IGNORECASE,
)

LANGUAGE_NAMES = {
    "en": "English", "fr": "French", "de": "German", "es": "Spanish",
    "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "ru": "Russian",
    "zh-cn": "Chinese", "zh-tw": "Chinese", "ja": "Japanese", "ko": "Korean",
    "ar": "Arabic", "hi": "Hindi", "mr": "Marathi", "gu": "Gujarati",
    "ta": "Tamil", "te": "Telugu", "kn": "Kannada", "bn": "Bengali",
}

CANONICAL_LABELS = {
    "Invoice_No": [
        "invoice no.", "invoice no", "invoice number", "invoice #", "inv no", "inv #",
        "bill no", "bill number", "credit note no", "credit memo no", "receipt no",
        "challan no", "doc no", "document no", "reference no", "ref no",
        "बिल क्रमांक", "बीजक संख्या", "क्रमांक", "इनवॉइस नंबर", "इनव्हॉईस क्रमांक",
        "ભરતિયા નંબર", "બિલ નંબર", "விலைப்பட்டியல் எண்", "பில் எண்",
        "facture n°", "n° de facture", "numéro de facture",
        "rechnungsnummer", "rechnung nr", "rechnungs-nr",
        "número de factura", "nº de factura", "factura no",
    ],
    "Invoice_Date": [
        "invoice date", "dated", "bill date", "issue date", "date of issue", "date",
        "दिनांक", "तारीख", "बिल दिनांक", "તારીખ", "தேதி",
        "date de facture", "rechnungsdatum", "datum", "fecha de factura", "fecha",
    ],
    "Due_Date": [
        "due date", "payment due", "pay by",
        "देय तिथि", "अंतिम तिथि", "देय दिनांक", "ચૂકવણીની તારીખ", "செலுத்த வேண்டிய தேதி",
        "date d'échéance", "échéance", "fälligkeitsdatum", "zahlbar bis",
        "fecha de vencimiento", "vencimiento",
    ],
    "Subtotal": [
        "subtotal", "sub total", "sub-total", "taxable value", "taxable amount",
        "उप-योग", "उप योग", "उपएकूण", "करयोग्य मूल्य", "இடைத் தொகை",
        "sous-total", "total ht", "zwischensumme", "nettobetrag",
        "base imponible", "subtotale", "imponibile",
    ],
    "Tax_Amount": [
        "total tax amount", "total tax", "tax amount", "add: cgst", "add: sgst",
        "cgst on sales", "sgst on sales", "igst", "cgst", "sgst",
        "vat", "sales tax", "tva", "mwst.", "mwst", "ust", "iva", "impuesto",
        "कर राशि", "एकूण कर", "જીએસટી", "வரித் தொகை",
    ],
    "Total_Amount": [
        "total amount after tax", "grand total", "total amount payable", "total amount",
        "amount due", "total payable", "net payable", "amount payable",
        "balance due", "invoice total", "total due", "total",
        "कुल राशि", "कुल देय", "एकूण रक्कम", "एकूण देय", "કુલ રકમ", "மொத்தத் தொகை",
        "montant total", "total ttc", "gesamtbetrag", "endbetrag", "importe total",
    ],
    "Vendor_Name": [
        "invoice by", "billed by", "from", "seller", "supplier", "issued by", "vendor",
        "विक्रेता", "प्रेषक", "વિક્રેતા", "விற்பனையாளர்", "fournisseur", "lieferant", "proveedor",
    ],
    "Customer_Name": [
        "buyer (bill to)", "billing details", "billed to", "bill to", "invoice to",
        "rechnungsempfänger", "fatturato a", "facturé à", "facturar a",
        "m/s", "customer detail", "customer", "buyer", "client",
        "ship to", "credited to", "ग्राहक", "खरीदार", "ગ્રાહક", "வாடிக்கையாளர்",
        "kunde", "cliente",
    ],
}

BAD_INV_WORDS = {"date", "dated", "no", "number", "invoice", "bill", "tax", "pan", "gstin", "total", "page"}


def clean_for_excel(value: Any) -> str:
    if value is None:
        return ""
    return ILLEGAL_EXCEL_CHARS_RE.sub("", str(value)).strip()


def to_float(x: str) -> float:
    s = str(x).strip()
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        # European decimal comma (e.g. 362,95) vs Indian/US thousands comma
        parts = s.split(",")
        if len(parts[-1]) == 2:
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return 0.0


def fmt_amount(val: float) -> str:
    return f"{val:,.2f}"


def extract_only_amount(raw_val: str, full_text: str = "", allow_doc_fallback: bool = False) -> str:
    text = DATE_RE.sub(" ", str(raw_val or ""))
    nums = AMOUNT_NUM_RE.findall(text)
    if not nums and allow_doc_fallback and full_text:
        clean_doc = DATE_RE.sub(" ", full_text)
        nums = AMOUNT_NUM_RE.findall(clean_doc)
    if not nums:
        return ""
    return max(nums, key=to_float)


def is_valid_tax(val: str) -> bool:
    if not val or "@" in val or "[" in val:
        return False
    s = val.strip()
    if GSTIN_RE.search(s):
        return False
    if len(s) >= 8 and s[:2].isalpha() and s[2:].isdigit():
        return False
    return bool(AMOUNT_NUM_RE.search(s) or any(ch.isdigit() for ch in s))


def clean_invoice_no(raw_val: str, detected_dates: List[str]) -> str:
    val = str(raw_val or "").strip()
    if not val:
        return ""
    val = re.split(r"\s+(?:PAN|GSTIN|Date|Dated|Invoice\s*Date|Due\s*Date|State|Code)\b", val, maxsplit=1, flags=re.IGNORECASE)[0]
    val = val.strip(" :-_.,#")
    if not val or val.lower() in BAD_INV_WORDS or val in detected_dates:
        return ""
    if re.match(r"^[A-Za-z]-\d{2,4}$", val):
        return ""
    if not any(ch.isdigit() for ch in val):
        return ""
    return val


def clean_party_name(val: str) -> str:
    if not val:
        return ""
    s = re.split(r"\b(?:Invoice\s*No|Invoice\s*Date|Due\s*Date|Dated|GSTIN|PAN|Phone|Email|E-Mail|Address)\b", val, maxsplit=1, flags=re.IGNORECASE)[0]
    s = s.strip(" :,-_.\t")
    if s.lower() in {"invoice by", "invoice to", "buyer", "customer", "detail", "details", "shipping details", "billing details", ""}:
        return ""
    return s


def detect_document_language(text: str) -> str:
    if not text:
        return "English"
    for ch in text:
        code = ord(ch)
        if 0x0900 <= code <= 0x097F:
            return "Hindi/Marathi (Devanagari)"
        if 0x0B80 <= code <= 0x0BFF:
            return "Tamil"
        if 0x0A80 <= code <= 0x0AFF:
            return "Gujarati"
        if 0x0C00 <= code <= 0x0C7F:
            return "Telugu"
        if 0x0C80 <= code <= 0x0CFF:
            return "Kannada"
    try:
        cleaned = re.sub(r"[\d\W_]+", " ", text).strip()
        if len(cleaned) >= 15:
            code = detect(cleaned).lower()
            return LANGUAGE_NAMES.get(code, code.upper())
    except Exception:
        pass
    return "English"


def classify_invoice_type(lines: List[str]) -> str:
    header = " ".join(lines[:15]).lower()
    if any(k in header for k in ["credit note", "credit memo", "क्रेडिट नोट", "avoir"]):
        return "Credit Note"
    if any(k in header for k in ["debit note", "डेबिट नोट"]):
        return "Debit Note"
    if any(k in header for k in ["proforma", "performa", "estimate", "quotation", "प्रोफॉर्मा", "प्रोफार्मा"]):
        return "Proforma Invoice"
    if any(k in header for k in ["timesheet", "consulting", "hours worked", "milestone"]):
        return "Consulting / Timesheet Invoice"
    if any(k in header for k in ["rent", "lease", "भाडे", "किराया"]):
        return "Rent Invoice"
    if any(k in header for k in ["tax invoice", "gst invoice", "कर बीजक", "facture", "rechnung", "factura"]):
        return "Tax Invoice"
    return "Standard Invoice"


def normalize_key(raw_key: str) -> str:
    key_low = raw_key.lower().strip(" :#.-_\t")
    if "gstin" in key_low or "uin" in key_low:
        return clean_for_excel(raw_key)
    for canonical, aliases in CANONICAL_LABELS.items():
        for alias in aliases:
            if key_low == alias:
                return canonical
    for canonical, aliases in CANONICAL_LABELS.items():
        for alias in aliases:
            if len(alias) >= 4 and alias in key_low:
                return canonical
    return clean_for_excel(raw_key)


def unpack_block_lines(blocks: List[Dict[str, Any]]) -> List[str]:
    lines: List[str] = []
    for b in blocks:
        raw_val = b.get("text", "") if isinstance(b, dict) else b
        if isinstance(raw_val, list):
            parts = [str(x) for x in raw_val]
        else:
            txt = str(raw_val)
            if txt.strip().startswith("[") and txt.strip().endswith("]"):
                try:
                    parsed = ast.literal_eval(txt)
                    parts = [str(x) for x in parsed] if isinstance(parsed, list) else txt.splitlines()
                except Exception:
                    parts = txt.splitlines()
            else:
                parts = txt.splitlines()
        for ln in parts:
            cl = clean_for_excel(ln)
            if cl:
                lines.append(cl)
    return lines


def detect_vendor_name(lines: List[str]) -> str:
    for ln in lines[:10]:
        if TITLE_SKIP_RE.match(ln) or GSTIN_RE.search(ln) or "@" in ln:
            continue
        cleaned = TRAILING_TITLE_RE.sub("", ln).strip(" :,-_.")
        if cleaned and COMPANY_HINT_RE.search(cleaned):
            return cleaned
    return ""


def detect_tax_and_subtotal(full_text: str, lines: List[str]) -> tuple:
    subtotal = ""
    tax_total = ""

    # Subtotal: explicit multilingual label match
    m_sub = re.search(
        r"\b(?:sub[\s\-]?total|sous[\s\-]?total|zwischensumme|taxable\s+value|taxable\s+amount|base\s+imponible|उप[\s\-]?योग|उपएकूण|இடைத்\s*தொகை)\b[^\d\n]{0,25}?(\d{1,3}(?:[.,]\d{2,3})*[.,]\d{2}|\d+[.,]\d{2})",
        full_text,
        re.IGNORECASE,
    )
    if m_sub:
        subtotal = m_sub.group(1)
    else:
        # Fallback: HSN/SAC summary row "Total 1,000.00 90.00 90.00 180.00" (4+ decimal numbers)
        for ln in lines:
            if re.match(r"^\s*total\b", ln, re.IGNORECASE):
                nums = AMOUNT_NUM_RE.findall(ln)
                if len(nums) >= 4:
                    subtotal = nums[0]
                    break

    # Tax Amount: explicit combined "Total Tax" line
    m_tax = re.search(
        r"\b(?:total\s+tax(?:\s+amount)?|mwst\.?|tva|iva)\b[^\d\n]{0,20}?(\d{1,3}(?:[.,]\d{2,3})*[.,]\d{2}|\d+[.,]\d{2})",
        full_text,
        re.IGNORECASE,
    )
    if m_tax:
        tax_total = m_tax.group(1)
    else:
        # Sum first non-zero CGST* + SGST* (handles CGST2.5, SGST2.5, etc.)
        cgst_vals, sgst_vals = [], []
        for ln in lines:
            if re.search(r"\bcgst[\d.\s%]*", ln, re.IGNORECASE):
                nums = [to_float(x) for x in AMOUNT_NUM_RE.findall(ln)]
                nums = [n for n in nums if n > 0]
                if nums:
                    cgst_vals.append(nums[-1])
            elif re.search(r"\bsgst[\d.\s%]*", ln, re.IGNORECASE):
                nums = [to_float(x) for x in AMOUNT_NUM_RE.findall(ln)]
                nums = [n for n in nums if n > 0]
                if nums:
                    sgst_vals.append(nums[-1])
        if cgst_vals or sgst_vals:
            c = cgst_vals[0] if cgst_vals else 0.0
            s = sgst_vals[0] if sgst_vals else 0.0
            if (c + s) > 0:
                tax_total = fmt_amount(c + s)

    return subtotal, tax_total


def hybrid_extract(blocks: List[Dict[str, Any]], pdf_name: str = "", use_llm: bool = False, **kwargs) -> Dict[str, Any]:
    lines = unpack_block_lines(blocks)
    full_text = "\n".join(lines)
    detected_dates = list(dict.fromkeys(DATE_RE.findall(full_text)))

    result: Dict[str, Any] = {
        "PDF_File": pdf_name,
        "Invoice_Type": classify_invoice_type(lines),
        "Language": detect_document_language(full_text),
        "Invoice_No": "",
        "Invoice_Date": "",
        "Due_Date": "",
        "Subtotal": "",
        "Tax_Amount": "",
        "Total_Amount": "",
        "Vendor_Name": "",
        "Customer_Name": "",
        "Detected_GSTINs": sorted(set(GSTIN_RE.findall(full_text))),
        "Detected_Emails": sorted(set(EMAIL_RE.findall(full_text))),
        "Detected_Dates": detected_dates,
    }

    text_line_idx = 1
    i = 0
    while i < len(lines):
        line = lines[i]
        matched = False

        if ":" in line:
            left, right = line.split(":", 1)
            right = clean_for_excel(right)
            canon = normalize_key(left)
            if canon in CANONICAL_LABELS:
                val = right
                if not val and i + 1 < len(lines):
                    val = lines[i + 1]
                    i += 1
                if canon == "Tax_Amount" and not is_valid_tax(val):
                    val = ""
                if canon == "Invoice_No":
                    val = clean_invoice_no(val, detected_dates)
                if canon in ("Vendor_Name", "Customer_Name"):
                    val = clean_party_name(val)
                if val and not result.get(canon):
                    result[canon] = val
                matched = True
            elif left.strip() and right:
                result[clean_for_excel(left)] = right
                matched = True

        if not matched and MULTI_SPACE_SPLIT_RE.search(line):
            parts = MULTI_SPACE_SPLIT_RE.split(line, maxsplit=1)
            if len(parts) == 2:
                left, right = parts[0].strip(), clean_for_excel(parts[1])
                canon = normalize_key(left)
                if canon in CANONICAL_LABELS and right:
                    if canon == "Tax_Amount" and not is_valid_tax(right):
                        pass
                    elif canon == "Invoice_No":
                        cand = clean_invoice_no(right, detected_dates)
                        if cand and not result.get(canon):
                            result[canon] = cand
                    elif canon in ("Vendor_Name", "Customer_Name"):
                        cand = clean_party_name(right)
                        if cand and not result.get(canon):
                            result[canon] = cand
                    elif not result.get(canon):
                        result[canon] = right
                    matched = True

        if not matched:
            low_line = line.lower().strip(" :#.-_\t")
            for canon, aliases in CANONICAL_LABELS.items():
                if result.get(canon):
                    continue
                for alias in aliases:
                    if low_line == alias or low_line.startswith(alias + " "):
                        rest = line[len(alias):].strip(" :#.-_\t")
                        if not rest and i + 1 < len(lines):
                            rest = lines[i + 1]
                            i += 1
                        if rest:
                            if canon == "Tax_Amount" and not is_valid_tax(rest):
                                continue
                            if canon == "Invoice_No":
                                rest = clean_invoice_no(rest, detected_dates)
                                if not rest:
                                    continue
                            if canon in ("Vendor_Name", "Customer_Name"):
                                rest = clean_party_name(rest)
                                if not rest:
                                    continue
                            result[canon] = clean_for_excel(rest)
                            matched = True
                            break
                if matched:
                    break

        if not matched:
            result[f"TEXT_LINE_{text_line_idx}"] = line
            text_line_idx += 1

        i += 1

    # --- General Post-Processing ---

    # 1. Invoice_No fallback
    if not result["Invoice_No"]:
        for pat in INV_FALLBACK_PATTERNS:
            for m in pat.finditer(full_text):
                cand = clean_invoice_no(m.group(1) if m.lastindex else m.group(0), detected_dates)
                if cand:
                    result["Invoice_No"] = cand
                    break
            if result["Invoice_No"]:
                break

    # 2. Invoice_Date
    m_inv_dt = re.search(r"\b(?:invoice|bill|issue)\s*date\s*[:#\-]?\s*(\d{1,2}[-/\.\s][A-Za-z0-9]{2,9}[-/\.\s]\d{2,4})", full_text, re.IGNORECASE)
    if m_inv_dt:
        result["Invoice_Date"] = m_inv_dt.group(1).strip()
    elif result["Invoice_Date"]:
        result["Invoice_Date"] = re.split(r"\s+(?:SAC|HSN|Due|Bill|PAN|GSTIN)\b", result["Invoice_Date"], maxsplit=1, flags=re.IGNORECASE)[0].strip()
    if not result["Invoice_Date"] and detected_dates:
        result["Invoice_Date"] = detected_dates[0]

    # 3. Due_Date (strictly only when a due-date label exists)
    m_due_dt = re.search(r"\b(?:due\s*date|payment\s*due|pay\s*by|échéance|vencimiento)\s*[:#\-]?\s*(\d{1,2}[-/\.\s][A-Za-z0-9]{2,9}[-/\.\s]\d{2,4})", full_text, re.IGNORECASE)
    if m_due_dt:
        result["Due_Date"] = m_due_dt.group(1).strip()

    # 4. Vendor_Name cleanup & header fallback
    if result["Vendor_Name"]:
        result["Vendor_Name"] = TRAILING_TITLE_RE.sub("", result["Vendor_Name"]).strip(" :,-_.")
    if not result["Vendor_Name"]:
        result["Vendor_Name"] = detect_vendor_name(lines)

    # 5. Customer_Name cleanup
    if result["Customer_Name"]:
        result["Customer_Name"] = clean_party_name(result["Customer_Name"])

    # 6. Subtotal, Tax_Amount, Total_Amount
    det_sub, det_tax = detect_tax_and_subtotal(full_text, lines)
    sub_num = extract_only_amount(result.get("Subtotal", ""))
    result["Subtotal"] = sub_num or det_sub

    if det_tax:
        result["Tax_Amount"] = det_tax
    elif result.get("Tax_Amount") and is_valid_tax(result["Tax_Amount"]):
        result["Tax_Amount"] = extract_only_amount(result["Tax_Amount"]) or result["Tax_Amount"]
    else:
        result["Tax_Amount"] = ""

    tot_num = extract_only_amount(result.get("Total_Amount", ""), full_text, allow_doc_fallback=True)
    if tot_num:
        result["Total_Amount"] = tot_num

    # 7. Show "-" for any standard field that is genuinely empty
    for field in ("Invoice_No", "Invoice_Date", "Due_Date", "Subtotal", "Tax_Amount", "Total_Amount", "Vendor_Name", "Customer_Name"):
        if not str(result.get(field, "")).strip():
            result[field] = "-"

    result["Raw_Text"] = full_text
    return result