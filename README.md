# Invoice Parser Scaffold

Minimal scaffold to extract structured JSON from invoices (no hardcoded field names).
Features:
- PDF text & layout extraction (pdfplumber)
- Block & table detection (layout_analyzer)
- Hybrid extractor: rule-based + optional local LLM (ctransformers)
- Exports: JSON, Excel; optional DB insert (MySQL/SQLite)
- CLI demo: `python app.py parse samples/your_invoice.pdf`

Requirements:
- Python 3.10/3.11 recommended
- Install deps: `pip install -r requirements.txt`
- Optional: install `ctransformers` and place a GGUF model in `models/` for semantic labeling.
- cd C:\Users\qures\Downloads\invoice_parser_scaffold
- python app.py parse "samples/112 Nabi Tech Solution Pvt Ltd.pdf" --outdir output

Run demo: