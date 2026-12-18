
import pdfplumber
from typing import List, Dict

def extract_pages_text_with_chars(pdf_path: str) -> List[Dict]:
    """
    Returns list of pages, each page is dict:
      { "page_number": int, "text": str, "chars": page.chars }
    """
    pages = []
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            chars = page.chars if hasattr(page, "chars") else []
            pages.append({"page_number": i, "text": text, "chars": chars})
    return pages

def extract_text_plain(pdf_path: str) -> str:
    pages = extract_pages_text_with_chars(pdf_path)
    return "\n\n".join(p["text"] for p in pages)
