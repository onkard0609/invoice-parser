import os
import re
import json
import time
import email
import select
import imaplib
import threading
from datetime import datetime
from email.header import decode_header
from email.utils import parseaddr
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(override=True)

ALLOWED_EXTS = {
    ".pdf",
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".webp",
    ".bmp", ".tif", ".tiff", ".gif", ".heic", ".avif",
    ".docx", ".doc",
    ".xlsx", ".xls", ".xlsm", ".ods",
    ".csv", ".tsv",
    ".txt", ".md", ".markdown", ".log", ".rtf",
    ".json", ".xml", ".html", ".htm", ".eml",
}

WATCH_DIR = Path("incoming_invoices")
WATCH_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = Path("email_state.json")
STATE_LOCK = threading.Lock()

PWD_HINT_RE = re.compile(
    r"(?:password|passcode|pwd|pin)\s*(?:is|:|=|-)\s*['\"]?([A-Za-z0-9@#\$%\^&\*_\-!]{4,32})",
    re.IGNORECASE,
)


def load_state() -> dict:
    with STATE_LOCK:
        if STATE_FILE.exists():
            try:
                return json.loads(STATE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}


def save_state(user: str, uid: int):
    with STATE_LOCK:
        data = {}
        if STATE_FILE.exists():
            try:
                data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        data[user] = uid
        STATE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def clean_filename(name: str) -> str:
    decoded_parts = decode_header(name)
    chunks = []
    for part, enc in decoded_parts:
        if isinstance(part, bytes):
            chunks.append(part.decode(enc or "utf-8", errors="ignore"))
        else:
            chunks.append(part)
    full_name = "".join(chunks)
    for ch in r'\/:*?"<>|':
        full_name = full_name.replace(ch, "_")
    return full_name.strip()


def extract_body_text(msg) -> str:
    parts = []
    for part in msg.walk():
        if part.get_content_type() == "text/plain" and not part.get_filename():
            payload = part.get_payload(decode=True)
            if payload:
                parts.append(payload.decode("utf-8", errors="ignore"))
    return "\n".join(parts)


def extract_password_hints(body_text: str) -> list[str]:
    return list(dict.fromkeys(PWD_HINT_RE.findall(body_text)))


def get_all_uids(mail) -> list[int]:
    status, data = mail.uid("search", None, "ALL")
    if status != "OK" or not data[0]:
        return []
    return [int(u) for u in data[0].split()]


def process_new_emails(mail, user: str, counter: int) -> int:
    uids = get_all_uids(mail)
    if not uids:
        return counter

    latest_uid = uids[-1]
    state = load_state()

    # First run: bookmark current latest email so old backlog is skipped
    if user not in state:
        save_state(user, latest_uid)
        print(f"[EMAIL] ({user}) Initialized at latest UID {latest_uid} — waiting for new emails...")
        return counter

    last_uid = int(state[user])
    new_uids = [u for u in uids if u > last_uid]
    if not new_uids:
        return counter

    for uid in new_uids:
        status, data = mail.uid("fetch", str(uid), "(RFC822)")
        if status != "OK" or not data or not data[0]:
            continue

        msg = email.message_from_bytes(data[0][1])
        _, sender_email = parseaddr(msg.get("From", ""))
        body_text = extract_body_text(msg)
        password_hints = extract_password_hints(body_text)

        # Shared timestamp per email so all attachments group into ONE batch
        email_stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        account_tag = user.split("@")[0].replace(".", "_")

        for part in msg.walk():
            filename = part.get_filename()
            if not filename:
                continue

            safe_name = clean_filename(filename)
            ext = Path(safe_name).suffix.lower()
            if ext not in ALLOWED_EXTS:
                print(f"[EMAIL] ({user}) Skipped unsupported extension: {safe_name}")
                continue

            payload = part.get_payload(decode=True)
            if not payload:
                continue

            counter += 1
            ordered_name = f"{email_stamp}_{counter:03d}_{account_tag}_{safe_name}"

            tmp_path = WATCH_DIR / f"{ordered_name}.tmp"
            final_path = WATCH_DIR / ordered_name
            tmp_path.write_bytes(payload)
            tmp_path.rename(final_path)

            meta_path = WATCH_DIR / f"{ordered_name}.meta.json"
            meta_path.write_text(
                json.dumps(
                    {
                        "sender_email": sender_email,
                        "password_hints": password_hints,
                        "account": user,
                        "uid": uid,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            print(f"[EMAIL] ({user}) INSTANT UID {uid} Saved -> {final_path.name}")

        # Advance bookmark so this email is never fetched again
        save_state(user, uid)

    return counter


def wait_for_push(mail, timeout: int = 120):
    """Hold the IMAP socket open with IDLE until Gmail pushes EXISTS."""
    tag = mail._new_tag().decode()
    mail.send(f"{tag} IDLE\r\n".encode())
    mail.readline()  # '+ idling'

    sock = mail.socket()
    start = time.time()
    try:
        while time.time() - start < timeout:
            ready, _, _ = select.select([sock], [], [], 1.0)
            if ready:
                line = mail.readline().decode(errors="ignore")
                if "EXISTS" in line or "RECENT" in line:
                    break
    finally:
        mail.send(b"DONE\r\n")
        while True:
            resp = mail.readline().decode(errors="ignore")
            if not resp or resp.startswith(tag):
                break


def listen_account(account: dict):
    host = account.get("host", "imap.gmail.com")
    port = int(account.get("port", 993))
    user = account.get("user")
    password = account.get("password")
    if not (user and password):
        return

    counter = 0
    while True:
        mail = None
        try:
            mail = imaplib.IMAP4_SSL(host, port)
            mail.login(user, password)
            mail.select("INBOX")
            print(f"[EMAIL] ({user}) Connected — real-time IDLE push active -> '{WATCH_DIR.resolve()}'")

            # Immediately catch anything that arrived while offline / overnight
            counter = process_new_emails(mail, user, counter)

            while True:
                wait_for_push(mail, timeout=120)
                counter = process_new_emails(mail, user, counter)

        except KeyboardInterrupt:
            if mail:
                try:
                    mail.logout()
                except Exception:
                    pass
            break
        except Exception as exc:
            print(f"[EMAIL] Reconnecting {user} after error: {exc}")
            time.sleep(3)


def main():
    raw_accounts = os.getenv("EMAIL_ACCOUNTS", "[]")
    try:
        accounts = json.loads(raw_accounts)
    except json.JSONDecodeError as exc:
        print(f"[EMAIL] Invalid JSON in EMAIL_ACCOUNTS in .env: {exc}")
        return

    if not accounts:
        print("[EMAIL] No accounts found in EMAIL_ACCOUNTS in .env")
        return

    threads = []
    for acc in accounts:
        t = threading.Thread(target=listen_account, args=(acc,), daemon=True)
        t.start()
        threads.append(t)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[EMAIL] Stopping listeners...")


if __name__ == "__main__":
    main()