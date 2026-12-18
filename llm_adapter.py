from json_repair import repair_json

def safe_json_loads(text: str):
    """Tries normal JSON load, otherwise repairs broken JSON."""
    try:
        return json.loads(text)
    except:
        try:
            return json.loads(repair_json(text))
        except Exception as e:
            print("❌ JSON repair failed:", e)
            print("Raw text:", text)
            return None



# Adapter for local LLM using ctransformers + automatic JSON repair

import os
import json
from typing import Optional
import config
from json_repair import repair_json


def safe_json_loads(text: str):
    """Tries normal JSON load, otherwise repairs broken JSON."""
    try:
        return json.loads(text)
    except:
        try:
            repaired = repair_json(text)
            return json.loads(repaired)
        except Exception as e:
            print("❌ JSON fix failed:", e)
            print("Raw text:", text)
            return None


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
    if config.USE_LLM and config.LLM_BACKEND == "ctransformers":
        return llm_ctransformers
    return llm_dummy
