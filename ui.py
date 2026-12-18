import os
import json
import tempfile
from datetime import datetime
import pandas as pd
import streamlit as st
from app import parse_pdf
from exporter import flatten_json_for_excel

OUTPUT_DIR = "output"
MASTER_EXCEL = os.path.join(OUTPUT_DIR, "extracted_invoices.xlsx")

def evaluate_from_dict(structured: dict) -> dict:
    ignore_keys = {"PDF_File", "Detected_GSTINs", "Detected_Dates", "Blocks"}
    named_fields = {
        k: v for k, v in structured.items()
        if k not in ignore_keys and not k.startswith("TEXT_LINE") and str(v).strip() != ""
    }
    text_line_fallbacks = [
        k for k in structured.keys() if k.startswith("TEXT_LINE")
    ]

    has_dates = len(structured.get("Detected_Dates", [])) > 0
    has_gstin = len(structured.get("Detected_GSTINs", [])) > 0
    has_invoice_no = any(
        any(w in k.lower() for w in ["invoice", "credit note", "bill", "receipt"]) and ("#" in k.lower() or "no" in k.lower())
        for k, v in named_fields.items() if str(v).strip()
    )
    has_amount = any(
        any(w in k.lower() for w in ["total", "amount", "payable", "credit"]) and str(v).strip()
        for k, v in named_fields.items()
    )

    total_lines = len(named_fields) + len(text_line_fallbacks)
    structure_ratio = (len(named_fields) / total_lines) if total_lines > 0 else 0.0
    checklist_score = sum([has_dates, has_gstin, has_invoice_no, has_amount]) / 4.0

    quality_score = round(((structure_ratio * 0.6) + (checklist_score * 0.4)) * 100, 1)

    return {
        "Extraction_Accuracy_%": quality_score,
        "Named_Fields": len(named_fields),
        "Unparsed_Lines": len(text_line_fallbacks),
    }

def get_metrics_for_excel(excel_filename: str, df: pd.DataFrame) -> dict:
    # 1. If the Excel file already has accuracy columns saved inside it
    if "Extraction_Accuracy_%" in df.columns:
        return {
            "Extraction_Accuracy_%": round(df["Extraction_Accuracy_%"].mean(), 1),
            "Named_Fields": int(df["Named_Fields"].sum()) if "Named_Fields" in df.columns else 0,
            "Unparsed_Lines": int(df["Unparsed_Lines"].sum()) if "Unparsed_Lines" in df.columns else 0,
        }

    # 2. Otherwise, check the matching .json file in output/ so older files work too
    base_name = os.path.splitext(excel_filename)[0]
    json_path = os.path.join(OUTPUT_DIR, f"{base_name}.json")
    if os.path.exists(json_path):
        with open(json_path, "r", encoding="utf-8") as jf:
            structured = json.load(jf)
        return evaluate_from_dict(structured)

    # 3. Fallback: compute directly from the Excel columns
    ignore_cols = {"PDF_File", "Extraction_Accuracy_%", "Named_Fields", "Unparsed_Lines"}
    named_cols = [
        c for c in df.columns
        if c not in ignore_cols and not c.startswith("TEXT_LINE") and not c.startswith("Blocks_") and not c.startswith("Detected_")
    ]
    text_cols = [c for c in df.columns if c.startswith("TEXT_LINE")]
    total = len(named_cols) + len(text_cols)
    acc = round((len(named_cols) / total) * 60, 1) if total > 0 else 0.0
    return {
        "Extraction_Accuracy_%": acc,
        "Named_Fields": len(named_cols),
        "Unparsed_Lines": len(text_cols),
    }

st.set_page_config(page_title="Invoice to Excel Extractor", layout="wide")
st.title("Kan Infotech - PDF Invoice to Excel Extractor")

tab1, tab2 = st.tabs(["Upload & Extract", "Saved Excel History"])

# --- TAB 1: UPLOAD & EXTRACT ---
with tab1:
    st.write("Upload one or more PDF invoices to extract structured data, check extraction accuracy, and store in Excel.")
    uploaded_files = st.file_uploader("Upload Invoice PDF(s)", type=["pdf"], accept_multiple_files=True)

    if uploaded_files and st.button("Extract & Save to Excel", type="primary"):
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        all_rows = []
        metrics_list = []

        for uploaded in uploaded_files:
            temp_dir = tempfile.mkdtemp()
            temp_path = os.path.join(temp_dir, uploaded.name)
            with open(temp_path, "wb") as f:
                f.write(uploaded.getbuffer())

            structured, json_path, excel_path = parse_pdf(temp_path, outdir=OUTPUT_DIR)
            metrics = evaluate_from_dict(structured)
            metrics_list.append(metrics)

            flat_row = flatten_json_for_excel(structured)
            flat_row.update(metrics)
            all_rows.append(flat_row)

            if excel_path and os.path.exists(excel_path):
                pd.DataFrame([flat_row]).to_excel(excel_path, index=False)

            st.success(f"Extracted: {uploaded.name} — Accuracy Score: {metrics['Extraction_Accuracy_%']}%")
            with st.expander(f"View JSON & Field Breakdown for {uploaded.name}"):
                st.json(structured)

        avg_acc = round(sum(m["Extraction_Accuracy_%"] for m in metrics_list) / len(metrics_list), 1)
        total_named = sum(m["Named_Fields"] for m in metrics_list)
        total_unparsed = sum(m["Unparsed_Lines"] for m in metrics_list)

        m1, m2, m3 = st.columns(3)
        m1.metric("Average Extraction Accuracy", f"{avg_acc}%")
        m2.metric("Clean Named Fields Extracted", total_named)
        m3.metric("Unparsed TEXT_LINE Fallbacks", total_unparsed)

        new_df = pd.DataFrame(all_rows)
        if os.path.exists(MASTER_EXCEL):
            existing_df = pd.read_excel(MASTER_EXCEL)
            combined_df = pd.concat([existing_df, new_df], ignore_index=True)
            combined_df = combined_df.drop_duplicates(subset=["PDF_File"], keep="last")
        else:
            combined_df = new_df

        combined_df.to_excel(MASTER_EXCEL, index=False)

        st.subheader("Latest Extracted Data")
        st.dataframe(new_df, use_container_width=True)

        with open(MASTER_EXCEL, "rb") as f:
            st.download_button(
                label="Download Master Excel (.xlsx)",
                data=f,
                file_name="extracted_invoices.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )

# --- TAB 2: VIEW & COMPARE PREVIOUS EXCEL SHEETS ---
with tab2:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    excel_files = sorted(
        [f for f in os.listdir(OUTPUT_DIR) if f.lower().endswith(".xlsx")],
        key=lambda x: os.path.getmtime(os.path.join(OUTPUT_DIR, x)),
        reverse=True
    )

    if not excel_files:
        st.info("No saved Excel files found yet. Upload a PDF in the first tab to generate one.")
    else:
        view_mode = st.radio(
            "Choose View Mode:",
            ["Inspect Single File", "Select Multiple Random Files & Compare Accuracy"],
            horizontal=True
        )

        if view_mode == "Inspect Single File":
            st.subheader("Single Saved Excel File")
            selected_file = st.selectbox("Select an Excel file to inspect:", excel_files)
            file_path = os.path.join(OUTPUT_DIR, selected_file)
            last_modified = datetime.fromtimestamp(os.path.getmtime(file_path)).strftime("%d-%b-%Y %I:%M %p")
            st.caption(f"Last updated: {last_modified}")

            df_preview = pd.read_excel(file_path)
            metrics = get_metrics_for_excel(selected_file, df_preview)

            c1, c2, c3 = st.columns(3)
            c1.metric("Extraction Accuracy", f"{metrics['Extraction_Accuracy_%']}%")
            c2.metric("Clean Named Fields", metrics["Named_Fields"])
            c3.metric("Unparsed TEXT_LINEs", metrics["Unparsed_Lines"])

            st.dataframe(df_preview, use_container_width=True)

            col1, col2 = st.columns([1, 4])
            with col1:
                with open(file_path, "rb") as f:
                    st.download_button(
                        label=f"Download {selected_file}",
                        data=f,
                        file_name=selected_file,
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    )
            with col2:
                if st.button(f"Delete {selected_file}"):
                    os.remove(file_path)
                    st.rerun()

        else:
            st.subheader("Compare Multiple Saved Files")
            individual_files = [f for f in excel_files if f != "extracted_invoices.xlsx"]
            default_selection = individual_files[:3] if len(individual_files) >= 3 else individual_files
            selected_multi = st.multiselect(
                "Pick any saved Excel files to view combined accuracy:",
                individual_files if individual_files else excel_files,
                default=default_selection
            )

            if selected_multi:
                summary_rows = []
                combined_dfs = []

                for fname in selected_multi:
                    fpath = os.path.join(OUTPUT_DIR, fname)
                    df_item = pd.read_excel(fpath)
                    m = get_metrics_for_excel(fname, df_item)
                    summary_rows.append({
                        "File_Name": fname,
                        "Extraction_Accuracy_%": m["Extraction_Accuracy_%"],
                        "Clean_Named_Fields": m["Named_Fields"],
                        "Unparsed_TEXT_LINEs": m["Unparsed_Lines"],
                    })
                    if "Extraction_Accuracy_%" not in df_item.columns:
                        df_item["Extraction_Accuracy_%"] = m["Extraction_Accuracy_%"]
                        df_item["Named_Fields"] = m["Named_Fields"]
                        df_item["Unparsed_Lines"] = m["Unparsed_Lines"]
                    combined_dfs.append(df_item)

                summary_df = pd.DataFrame(summary_rows)
                avg_multi_acc = round(summary_df["Extraction_Accuracy_%"].mean(), 1)
                total_multi_named = int(summary_df["Clean_Named_Fields"].sum())
                total_multi_unparsed = int(summary_df["Unparsed_TEXT_LINEs"].sum())

                mc1, mc2, mc3 = st.columns(3)
                mc1.metric(f"Average Accuracy ({len(selected_multi)} Files)", f"{avg_multi_acc}%")
                mc2.metric("Total Clean Named Fields", total_multi_named)
                mc3.metric("Total Unparsed TEXT_LINEs", total_multi_unparsed)

                st.write("**Per-File Accuracy Breakdown:**")
                st.dataframe(summary_df, use_container_width=True)

                st.write("**Combined Extracted Data:**")
                merged_df = pd.concat(combined_dfs, ignore_index=True)
                st.dataframe(merged_df, use_container_width=True)
