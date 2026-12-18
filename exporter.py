import os
import json
import pandas as pd
from typing import Dict, Any


# ---------------------------------------------------
# 1. Generic JSON Writer
# ---------------------------------------------------
def save_json(obj: Dict[str, Any], out_path: str):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------
# 2. Custom Flattening (Best for Horizontal Excel)
# ---------------------------------------------------
def flatten_json_for_excel(data, parent_key='', sep='_'):
    """
    Flatten nested JSON (dict + list) into ONE horizontal row.
    Lists become numbered fields:
         Items_1_Name, Items_2_Name, ...
    """
    flat_dict = {}

    if isinstance(data, dict):
        for key, value in data.items():
            new_key = f"{parent_key}{sep}{key}" if parent_key else key
            flat_dict.update(flatten_json_for_excel(value, new_key, sep))

    elif isinstance(data, list):
        for index, item in enumerate(data, start=1):
            new_key = f"{parent_key}{sep}{index}"
            flat_dict.update(flatten_json_for_excel(item, new_key, sep))

    else:
        # Base value → assign to column
        flat_dict[parent_key] = data

    return flat_dict


# ---------------------------------------------------
# 3. Excel Export (Single Horizontal Row)
# ---------------------------------------------------
def to_excel(structured: Dict[str, Any], out_path: str):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    # Flatten JSON fully
    flat = flatten_json_for_excel(structured)

    # Convert to DataFrame → ONE ROW
    df = pd.DataFrame([flat])

    # Save Excel
    df.to_excel(out_path, index=False)
    print(f"[Excel Saved] {out_path}")


# ---------------------------------------------------
# 4. Export Wrapper
# ---------------------------------------------------
def export_all(structured: Dict[str, Any], base_out: str):
    """
    Saves:
       base_out.json
       base_out.xlsx
    """
    json_path = f"{base_out}.json"
    excel_path = f"{base_out}.xlsx"

    save_json(structured, json_path)
    to_excel(structured, excel_path)

    return json_path, excel_path
