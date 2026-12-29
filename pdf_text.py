import pdfplumber
from typing import List, Dict, Optional
from pdfminer.pdfdocument import PDFPasswordIncorrect
from db_store import get_candidate_passwords


def open_pdf_smart(
    pdf_path: str,
    sender_email: str = "",
    extra_hints: Optional[List[str]] = None,
):
    """
    Opens a PDF normally first. If password-protected, tries candidate passwords
    from extra_hints, saved vendor_passwords in SQLite, and .env PDF_PASSWORDS.
    Raises PDFPasswordIncorrect if none work.
    """
    # 1. Try opening without a password
    try:
        return pdfplumber.open(pdf_path)
    except PDFPasswordIncorrect:
        pass

    # 2. Try candidate passwords in priority order
    candidates = get_candidate_passwords(
        sender_email=sender_email,
        extra_hints=extra_hints,
    )
    for pwd in candidates:
        try:
            return pdfplumber.open(pdf_path, password=pwd)
        except PDFPasswordIncorrect:
            continue

    # 3. None worked -> let auto_watcher move it to needs_password/
    raise PDFPasswordIncorrect(f"No matching password found for {pdf_path}")


def extract_pages_text_with_chars(
    pdf_path: str,
    sender_email: str = "",
    extra_hints: Optional[List[str]] = None,
) -> List[Dict]:
    """
    Returns list of pages, each page is dict:
      { "page_number": int, "text": str, "chars": page.chars }
    """
    pages = []
    with open_pdf_smart(
        pdf_path,
        sender_email=sender_email,
        extra_hints=extra_hints,
    ) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            chars = page.chars if hasattr(page, "chars") else []
            pages.append({"page_number": i, "text": text, "chars": chars})
    return pages


def extract_text_plain(
    pdf_path: str,
    sender_email: str = "",
    extra_hints: Optional[List[str]] = None,
) -> str:
    pages = extract_pages_text_with_chars(
        pdf_path,
        sender_email=sender_email,
        extra_hints=extra_hints,
    )
    return "\n\n".join(p["text"] for p in pages)