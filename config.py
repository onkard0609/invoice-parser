PDF_FOLDER = "samples"
OUTPUT_FOLDER = "output"
MODEL_PATH = "model/mistral-7b-instruct-v0.2.Q4_K_M.gguf"
USE_LLM = False
LLM_BACKEND = "ctransformers"
MAX_CHUNK_TOKENS = 400
DB_TYPE = "mysql"
SQLITE_PATH = "parsed_data.db"
MYSQL = {
    "host": "localhost",
    "user": "root",
    "password": "Hqureshi33@",
    "database": "pdf_parser"
}
