
import sqlalchemy as sa
import config
import os

def save_to_sqlite(structured: dict, db_path=None):
    db_path = db_path or config.SQLITE_PATH
    engine = sa.create_engine(f"sqlite:///{db_path}")
    meta = sa.MetaData()
    table = sa.Table(
        "parsed_kv",
        meta,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("pdf_file", sa.String),
        sa.Column("field_name", sa.String),
        sa.Column("field_value", sa.Text),
    )
    meta.create_all(engine)
    conn = engine.connect()
    # store flat kvs
    kvs = []
    for k,v in structured.items():
        if k in ("Tables","Blocks"):
            continue
        kvs.append({"pdf_file": structured.get("PDF_File"), "field_name": k, "field_value": str(v)})
    if kvs:
        conn.execute(table.insert(), kvs)
    conn.close()
    return db_path
