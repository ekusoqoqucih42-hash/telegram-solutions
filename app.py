import asyncio
import base64
import hmac
import os
import re
import sqlite3
import tempfile
import threading
import time
import requests
from flask import Flask, jsonify, render_template, request
from telethon import TelegramClient, functions, types
from telethon.tl.functions.channels import JoinChannelRequest

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
DB_PATH = os.path.join(BASE_DIR, "dashboard_data.db")
os.makedirs(TEMPLATES_DIR, exist_ok=True)

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "2026")
AUTO_CLEANUP_AFTER_RUN = True

DEFAULT_FIREBASE_URL = (
    os.environ.get(
        "FIREBASE_DB_URL",
        "https://my-solutions-124d4-default-rtdb.asia-southeast1.firebasedatabase.app",
    )
    .strip()
    .rstrip("/")
)

state = {
    "running": False,
    "stop_requested": False,
    "processed": 0,
    "success": 0,
    "failed": 0,
    "total": 0,
    "logs": [],
}
state_lock = threading.Lock()


def init_sqlite():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            name TEXT PRIMARY KEY,
            b64_data TEXT
        )
    """)
    conn.commit()
    conn.close()


init_sqlite()


def is_admin_authorized() -> bool:
    provided = (
        request.headers.get("X-Admin-Password")
        or (request.get_json(silent=True) or {}).get("admin_password")
        or request.form.get("admin_password")
        or ""
    ).strip()
    return bool(provided) and hmac.compare_digest(str(provided), str(ADMIN_PASSWORD))


def require_admin():
    if not is_admin_authorized():
        return jsonify({"error": "Invalid Admin Password. Enter 2026."}), 401
    return None


def add_log(level: str, msg: str):
    timestamp = time.strftime("%I:%M:%S %p")
    with state_lock:
        state["logs"].append({"time": timestamp, "level": level, "msg": msg})
        if len(state["logs"]) > 300:
            state["logs"].pop(0)


def safe_name(filename: str) -> str:
    base = os.path.basename(filename)
    if base.endswith(".session"):
        base = base[:-8]
    return re.sub(r"[^A-Za-z0-9_.-]", "_", base)


def normalize_username_or_link(raw: str) -> str:
    t = raw.strip()
    if t.startswith("https://t.me/"):
        t = t.replace("https://t.me/", "").split("/")[0]
    elif t.startswith("http://t.me/"):
        t = t.replace("http://t.me/", "").split("/")[0]
    if t and not t.startswith("@") and not t.lstrip("-").isdigit():
        t = "@" + t
    return t


def parse_message_link(raw: str):
    m = re.search(r"https?://t\.me/c/(\d+)/(\d+)", raw.strip())
    if m:
        chat_id = int("-100" + m.group(1))
        msg_id = int(m.group(2))
        return chat_id, [msg_id]

    m2 = re.search(r"https?://t\.me/([^/]+)/(\d+)", raw.strip())
    if m2:
        peer = "@" + m2.group(1).lstrip("@")
        msg_id = int(m2.group(2))
        return peer, [msg_id]

    return normalize_username_or_link(raw), []


def map_report_reason(reason_label: str):
    r = (reason_label or "").strip().lower()
    if "spam" in r:
        return types.InputReportReasonSpam()
    if "violence" in r:
        return types.InputReportReasonViolence()
    if "child" in r or "csam" in r:
        return types.InputReportReasonChildAbuse()
    if "porn" in r or "adult" in r or "illegal" in r:
        return types.InputReportReasonPornography()
    if "copyright" in r:
        return types.InputReportReasonCopyright()
    if "scam" in r or "fraud" in r or "fake" in r or "imperson" in r:
        return types.InputReportReasonFake()
    if "personal" in r or "geo" in r:
        return types.InputReportReasonGeoIrrelevant()
    return types.InputReportReasonOther()


def sqlite_set_setting(key: str, value: str):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


def sqlite_get_setting(key: str, default: str = "") -> str:
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row[0] if row else default


def get_firebase_url() -> str:
    saved = sqlite_get_setting("firebase_url", "").strip().rstrip("/")
    return saved or DEFAULT_FIREBASE_URL


def fb_put(path: str, payload):
    fb_url = get_firebase_url()
    if not fb_url:
        return False
    try:
        r = requests.put(f"{fb_url}/{path}.json", json=payload, timeout=15)
        return r.status_code in (200, 204)
    except Exception:
        return False


def fb_get(path: str):
    fb_url = get_firebase_url()
    if not fb_url:
        return None
    try:
        r = requests.get(f"{fb_url}/{path}.json", timeout=15)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def fb_delete(path: str):
    fb_url = get_firebase_url()
    if not fb_url:
        return False
    try:
        r = requests.delete(f"{fb_url}/{path}.json", timeout=15)
        return r.status_code in (200, 204)
    except Exception:
        return False


def save_config_to_db(api_id: str, api_hash: str, firebase_url: str = ""):
    clean_fb = (firebase_url or "").strip().rstrip("/") or DEFAULT_FIREBASE_URL
    sqlite_set_setting("api_id", api_id)
    sqlite_set_setting("api_hash", api_hash)
    sqlite_set_setting("firebase_url", clean_fb)
    fb_put("config", {"api_id": api_id, "api_hash": api_hash})


def load_config_from_db() -> dict:
    fb_cfg = fb_get("config")
    api_id = sqlite_get_setting("api_id", "")
    api_hash = sqlite_get_setting("api_hash", "")
    if isinstance(fb_cfg, dict):
        api_id = str(fb_cfg.get("api_id") or api_id)
        api_hash = str(fb_cfg.get("api_hash") or api_hash)
    return {
        "api_id": api_id,
        "api_hash": api_hash,
        "firebase_url": get_firebase_url(),
    }


def save_session_to_db(name: str, raw_bytes: bytes):
    b64_str = base64.b64encode(raw_bytes).decode("utf-8")
    conn = sqlite3.connect(DB_PATH)
    conn.execute("INSERT OR REPLACE INTO sessions (name, b64_data) VALUES (?, ?)", (name, b64_str))
    conn.commit()
    conn.close()
    fb_put(f"sessions/{name}", {"b64": b64_str})


def delete_session_from_db(name: str):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM sessions WHERE name = ?", (name,))
    conn.commit()
    conn.close()
    fb_delete(f"sessions/{name}")


def cleanup_processed_sessions(names: list[str]):
    if not names:
        return
    conn = sqlite3.connect(DB_PATH)
    for n in names:
        clean_n = safe_name(n)
        if clean_n:
            conn.execute("DELETE FROM sessions WHERE name = ?", (clean_n,))
            fb_delete(f"sessions/{clean_n}")
    conn.commit()
    try:
        conn.execute("VACUUM")
    except Exception:
        pass
    conn.close()


def sync_all_sessions_map() -> dict[str, bytes]:
    session_map: dict[str, bytes] = {}
    fb_sessions = fb_get("sessions")

    conn = sqlite3.connect(DB_PATH)
    if isinstance(fb_sessions, dict):
        for k, v in fb_sessions.items():
            clean_k = safe_name(k)
            if clean_k and isinstance(v, dict) and v.get("b64"):
                b64_str = v["b64"]
                conn.execute(
                    "INSERT OR REPLACE INTO sessions (name, b64_data) VALUES (?, ?)",
                    (clean_k, b64_str),
                )
                try:
                    session_map[clean_k] = base64.b64decode(b64_str.encode("utf-8"))
                except Exception:
                    pass
        conn.commit()

    rows = conn.execute("SELECT name, b64_data FROM sessions").fetchall()
    conn.close()

    for name, b64_str in rows:
        if name not in session_map and b64_str:
            try:
                session_map[name] = base64.b64decode(b64_str.encode("utf-8"))
            except Exception:
                pass

    return session_map


def get_all_session_names() -> list[str]:
    return sorted(sync_all_sessions_map().keys())


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/admin/auth", methods=["POST"])
def admin_auth():
    err = require_admin()
    if err:
        return err
    return jsonify({"status": "authenticated"})


@app.route("/api/admin/config", methods=["GET", "POST"])
def admin_config():
    err = require_admin()
    if err:
        return err

    if request.method == "GET":
        return jsonify(load_config_from_db())

    data = request.get_json(silent=True) or {}
    api_id = str(data.get("api_id", "")).strip()
    api_hash = str(data.get("api_hash", "")).strip()
    firebase_url = str(data.get("firebase_url", "")).strip()

    if not api_id.isdigit() or not api_hash:
        return jsonify({"error": "Please enter a valid numeric API_ID and API_HASH."}), 400

    save_config_to_db(api_id, api_hash, firebase_url)
    add_log("OK", "API Config saved to Firebase DB.")
    return jsonify({"status": "saved"})


@app.route("/api/admin/upload-session", methods=["POST"])
def upload_session():
    err = require_admin()
    if err:
        return err

    if "file" not in request.files:
        return jsonify({"error": "No file selected."}), 400

    up_file = request.files["file"]
    if not up_file.filename:
        return jsonify({"error": "Filename not found."}), 400

    clean_name = safe_name(up_file.filename)
    if not clean_name:
        return jsonify({"error": "Invalid filename."}), 400

    raw_bytes = up_file.read()
    if not raw_bytes:
        return jsonify({"error": "Empty file cannot be uploaded."}), 400

    save_session_to_db(clean_name, raw_bytes)
    add_log("OK", f"Session saved to Firebase DB: {clean_name}.session")
    return jsonify({"status": "uploaded", "session": clean_name})


@app.route("/api/admin/delete-session/<name>", methods=["DELETE"])
def delete_session(name: str):
    err = require_admin()
    if err:
        return err

    clean_name = safe_name(name)
    delete_session_from_db(clean_name)
    add_log("INF", f"Deleted session: {clean_name}.session")
    return jsonify({"status": "deleted"})


@app.route("/api/accounts", methods=["GET"])
def get_accounts():
    return jsonify({"accounts": get_all_session_names()})


async def resolve_msg_ids(client: TelegramClient, entity, scope: str, parsed_ids: list[int]) -> list[int]:
    if parsed_ids:
        return parsed_ids
    limit = 1
    sc = (scope or "").lower()
    if "10 messages" in sc:
        limit = 10
    elif "100 messages" in sc:
        limit = 100

    ids = []
    async for m in client.iter_messages(entity, limit=limit):
        if getattr(m, "id", None):
            ids.append(m.id)
    return ids


async def run_mass_report(client: TelegramClient, session_name: str, opts: dict) -> bool:
    report_type = opts.get("report_type", "Specific Message Link")
    targets = opts.get("targets") or []
    scope = opts.get("report_scope", "Post Only")
    reason_label = opts.get("report_reason", "Spam - Promoting Content")
    report_message = (opts.get("report_message") or "").strip() or "Reported via Telegram Solutions"
    delay = max(0.5, float(opts.get("delay", 1)))

    if not targets:
        add_log("ERR", f"[{session_name}] No targets provided.")
        return False

    reason_obj = map_report_reason(reason_label)
    any_ok = False

    for raw_target in targets:
        if state["stop_requested"]:
            break
        peer_ref, parsed_ids = parse_message_link(raw_target)
        add_log("INF", f"[{session_name}] Target: {raw_target}")
        entity = await client.get_entity(peer_ref)

        if report_type == "Profile Photo":
            photos = await client.get_profile_photos(entity, limit=1)
            if not photos:
                add_log("ERR", f"[{session_name}] No profile photo found for {raw_target}")
                continue
            await client(
                functions.account.ReportProfilePhotoRequest(
                    peer=entity,
                    photo_id=types.InputPhoto(
                        id=photos[0].id,
                        access_hash=photos[0].access_hash,
                        file_reference=photos[0].file_reference,
                    ),
                    reason=reason_obj,
                    message=report_message,
                )
            )
            add_log("OK", f"[{session_name}] Reported profile photo -> {reason_label}")
            any_ok = True
        else:
            msg_ids = await resolve_msg_ids(client, entity, scope, parsed_ids)
            if not msg_ids:
                add_log("ERR", f"[{session_name}] No messages found to report on {raw_target}")
                continue
            for mid in msg_ids:
                if state["stop_requested"]:
                    break
                await client(
                    functions.messages.ReportRequest(
                        peer=entity,
                        id=[mid],
                        reason=reason_obj,
                        message=report_message,
                    )
                )
                add_log("OK", f"[{session_name}] Reported message #{mid} -> {reason_label}")
                any_ok = True
                if len(msg_ids) > 1:
                    await asyncio.sleep(0.5)

        if len(targets) > 1 and not state["stop_requested"]:
            await asyncio.sleep(delay)

    return any_ok


async def process_single_session(
    session_name: str,
    session_bytes: bytes | None,
    module_code: str,
    opts: dict,
    api_id: int,
    api_hash: str,
    sem: asyncio.Semaphore,
) -> bool:
    if state["stop_requested"]:
        return False

    async with sem:
        if state["stop_requested"]:
            return False

        if not session_bytes:
            add_log("ERR", f"[{session_name}] Session not found in Database.")
            return False

        tmp_dir = tempfile.mkdtemp(prefix="tg_sess_")
        tmp_session_base = os.path.join(tmp_dir, session_name)
        with open(f"{tmp_session_base}.session", "wb") as f:
            f.write(session_bytes)

        client = TelegramClient(tmp_session_base, api_id, api_hash)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                add_log("ERR", f"[{session_name}] Session unauthorized or expired.")
                return False

            add_log("INF", f"[{session_name}] Connected")

            if module_code == "M12":
                return await run_mass_report(client, session_name, opts)

            if module_code == "M13":
                await client.send_message("SpamBot", "/start")
                await asyncio.sleep(2)
                msgs = await client.get_messages("SpamBot", limit=1)
                reply = msgs[0].text.splitlines()[0] if msgs and msgs[0].text else "No reply"
                add_log("OK", f"[{session_name}] SpamBot: {reply}")
                return True

            if module_code == "M4":
                targets = opts.get("targets") or []
                if not targets:
                    add_log("ERR", f"[{session_name}] No target provided.")
                    return False
                for raw_t in targets:
                    t_norm = normalize_username_or_link(raw_t)
                    ent = await client.get_entity(t_norm)
                    await client(JoinChannelRequest(ent))
                    add_log("OK", f"[{session_name}] Joined {t_norm}")
                return True

            if module_code == "M15":
                me = await client.get_me()
                add_log("OK", f"[{session_name}] ID: {me.id} | Premium: {getattr(me, 'premium', False)}")
                return True

            me = await client.get_me()
            add_log("OK", f"[{session_name}] Account valid (ID: {me.id})")
            return True

        except Exception as exc:
            add_log("ERR", f"[{session_name}] Error: {exc}")
            return False
        finally:
            if client.is_connected():
                try:
                    await client.disconnect()
                except Exception:
                    pass
            for fn in os.listdir(tmp_dir):
                try:
                    os.remove(os.path.join(tmp_dir, fn))
                except Exception:
                    pass
            try:
                os.rmdir(tmp_dir)
            except Exception:
                pass


async def run_pool(accounts: list[str], session_map: dict[str, bytes], module_code: str, opts: dict, api_id: int, api_hash: str):
    concurrency = max(1, min(15, int(opts.get("max_concurrent", 1) or 1)))
    delay = max(0.0, float(opts.get("delay", 1)))
    sem = asyncio.Semaphore(concurrency)

    async def runner(acc: str):
        ok = await process_single_session(acc, session_map.get(acc), module_code, opts, api_id, api_hash, sem)
        with state_lock:
            state["processed"] += 1
            if ok:
                state["success"] += 1
            else:
                state["failed"] += 1
        if delay > 0 and not state["stop_requested"]:
            await asyncio.sleep(delay)

    tasks = [asyncio.create_task(runner(acc)) for acc in accounts]
    await asyncio.gather(*tasks, return_exceptions=True)


def worker_loop(accounts: list[str], session_map: dict[str, bytes], module_code: str, opts: dict, api_id: int, api_hash: str):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(run_pool(accounts, session_map, module_code, opts, api_id, api_hash))
    finally:
        loop.close()
        if AUTO_CLEANUP_AFTER_RUN:
            try:
                cleanup_processed_sessions(accounts)
                add_log("INF", f"Cleaned up {len(accounts)} session(s) from Database.")
            except Exception as exc:
                add_log("ERR", f"Cleanup warning: {exc}")
        with state_lock:
            state["running"] = False
        if state["stop_requested"]:
            add_log("INF", "Execution stopped by user.")
        add_log("OK", f"DONE | {state['success']} sent | {state['failed']} failed")
        add_log("OK", "Module completed successfully!")


@app.route("/api/start", methods=["POST"])
def api_start():
    if state["running"]:
        return jsonify({"error": "A task is already running."}), 400

    cfg = load_config_from_db()
    api_id_str = str(cfg.get("api_id", "")).strip()
    api_hash = str(cfg.get("api_hash", "")).strip()

    if not api_id_str.isdigit() or not api_hash:
        return jsonify({"error": "Please save API_ID and API_HASH in Admin Panel first."}), 400

    payload = request.get_json(silent=True) or {}
    accounts = payload.get("accounts") or []
    module_code = payload.get("module") or "M12"
    targets = payload.get("targets") or []

    try:
        delay = max(0.5, float(payload.get("delay", 1)))
    except (TypeError, ValueError):
        delay = 1.0

    if not accounts:
        return jsonify({"error": "No accounts selected."}), 400

    session_map = sync_all_sessions_map()

    opts = {
        "targets": targets,
        "delay": delay,
        "report_type": payload.get("report_type", "Specific Message Link"),
        "report_scope": payload.get("report_scope", "Post Only"),
        "report_reason": payload.get("report_reason", "Spam - Promoting Content"),
        "additional_reason_1": payload.get("additional_reason_1", "None"),
        "additional_reason_2": payload.get("additional_reason_2", "None"),
        "report_message": payload.get("report_message", ""),
        "max_concurrent": payload.get("max_concurrent", 1),
    }

    with state_lock:
        state.update({
            "running": True,
            "stop_requested": False,
            "processed": 0,
            "success": 0,
            "failed": 0,
            "total": len(accounts),
            "logs": [],
        })

    add_log("INF", "STC configuration processed successfully")
    add_log("INF", f"Starting {module_code} on {len(accounts)} account(s)...")
    threading.Thread(
        target=worker_loop,
        args=(accounts, session_map, module_code, opts, int(api_id_str), api_hash),
        daemon=True,
    ).start()

    return jsonify({"status": "started"})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    state["stop_requested"] = True
    return jsonify({"status": "stopping"})


@app.route("/api/status", methods=["GET"])
def api_status():
    with state_lock:
        snapshot = dict(state)
        snapshot["logs"] = list(state["logs"])
    return jsonify(snapshot)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
