
"""
CLI entrypoint
Examples:
  python app.py parse samples/invoice.pdf --outdir output
"""
import argparse
import os
from pdf_text import extract_pages_text_with_chars, extract_text_plain
from layout_analyzer import cluster_lines_by_y, split_blocks, detect_table_from_block
from extractor import hybrid_extract
from llm_adapter import get_llm_func
from exporter import export_all
import config

def build_blocks_from_chars(chars_page):
    clustered = cluster_lines_by_y(chars_page)
    blocks = split_blocks(clustered)
    return blocks

def parse_pdf(pdf_path, outdir="output"):
    pages = extract_pages_text_with_chars(pdf_path)
    all_blocks = []
    # collect blocks page-wise
    for p in pages:
        blocks = build_blocks_from_chars(p["chars"])
        # fall back to raw text split if chars are empty
        if not blocks:
            txt = p["text"] or ""
            blks = [ [ln.strip()] for ln in txt.split("\n\n") if ln.strip() ]
            blocks.extend(blks)
        # prefix page number
        page_blocks = []
        for b in blocks:
            page_blocks.append(b)
        all_blocks.extend(page_blocks)

    raw_text = extract_text_plain(pdf_path)
    llm_func = get_llm_func()
    use_llm = (llm_func is not None)
    structured = hybrid_extract(all_blocks, raw_text, use_llm=use_llm, llm_func=llm_func)
    # set pdf filename
    structured["PDF_File"] = os.path.basename(pdf_path)
    # export
    os.makedirs(outdir, exist_ok=True)
    base = os.path.join(outdir, os.path.splitext(os.path.basename(pdf_path))[0])
    json_path, excel_path = export_all(structured, base)
    return structured, json_path, excel_path

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["parse"])
    parser.add_argument("path", help="PDF file or folder")
    parser.add_argument("--outdir", default="output")
    args = parser.parse_args()
    if args.command == "parse":
        if os.path.isdir(args.path):
            results = []
            for f in os.listdir(args.path):
                if f.lower().endswith(".pdf"):
                    p = os.path.join(args.path, f)
                    print("Parsing:", p)
                    structured, j, x = parse_pdf(p, outdir=args.outdir)
                    print("Saved:", j, x)
        else:
            structured, j, x = parse_pdf(args.path, outdir=args.outdir)
            print("Saved:", j, x)

if __name__ == "__main__":
    main()
