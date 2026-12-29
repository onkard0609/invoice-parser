# Adapter for local LLM (Ollama + ctransformers) with automatic JSON repair

import os
import json
import urllib.request
from typing import Optional
import config
from json_repair import repair_json

OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "qwen2.5:3b"


def safe_json_loads(text: str):
    """Tries normal JSON load, otherwise repairs broken JSON."""
    try:
        return json.loads(text)
    except Exception:
        try:
            repaired = repair_json(text)
            return json.loads(repaired)
        except Exception as e:
            print("❌ JSON fix failed:", e)
            print("Raw text:", text)
            return None


def extract_invoice_json_offline(raw_text: str, model: str = OLLAMA_MODEL) -> Optional[dict]:
    """Send raw extracted text to local Ollama (offline) and return structured JSON."""
    prompt = f"""You are a multilingual invoice data extractor. Extract all fields from the invoice text below (it may be in English, Hindi, Marathi, German, French, Spanish, Japanese, or another language).
Return ONLY valid JSON with these exact keys (use null if not found, do not invent values):
{{
  "Invoice_No": null,
  "Invoice_Date": null,
  "Due_Date": null,
  "Vendor_Name": null,
  "Customer_Name": null,
  "Currency": null,
  "Subtotal": null,
  "Tax_Amount": null,
  "Total_Amount": null,
  "Payment_Method": null,
  "Payment_Status": null,
  "Line_Items": [
    {{"description": "", "quantity": "", "unit_price": "", "amount": ""}}
  ]
}}

Invoice text:
{raw_text}
"""
    payload = json.dumps({
        "model": model,
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0},
    }).encode("utf-8")

    req = urllib.request.Request(
        OLLAMA_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return safe_json_loads(data.get("response", ""))


def llm_dummy(raw_text: str):
    return None


def llm_ctransformers(raw_text: str) -> Optional[dict]:
    try:
        from ctransformers import AutoModelForCausalLM
    except Exception:
        print("ctransformers not installed.")
        return None

    model_path = config.MODEL_PATH
    if not os.path.exists(model_path):
        print("Model file not found.")
        return None

    print("Loading model:", model_path)

    # Limit tokens for Mistral 7B
    WORD_LIMIT = 6000
    words = raw_text.split()
    if len(words) > WORD_LIMIT:
        raw_text = " ".join(words[:WORD_LIMIT])

    model = AutoModelForCausalLM.from_pretrained(
        model_path,
        model_type="mistral",
        gpu_layers=0,
        context_length=8192
    )

    prompt = f"""
You are an invoice-parsing assistant.
Extract ONLY valid JSON.

Fix incorrect numbers, quantities, and fields.

Text:
{raw_text}
"""

    raw_output = model(prompt, max_new_tokens=1024, temperature=0.1).strip()

    # Extract JSON
    start = raw_output.find("{")
    if start == -1:
        print("❌ No JSON found in response.")
        return None

    json_text = raw_output[start:]
    json_text = json_text.replace("```json", "").replace("```", "")

    return safe_json_loads(json_text)


def get_llm_func():
    backend = getattr(config, "LLM_BACKEND", "").lower()
    if getattr(config, "USE_LLM", False):
        if backend == "ollama":
            return extract_invoice_json_offline
        if backend == "ctransformers":
            return llm_ctransformers
    return llm_dummy