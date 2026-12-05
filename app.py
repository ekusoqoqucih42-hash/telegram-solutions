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
from telethon import TelegramClient
from telethon.tl.functions.channels import JoinChannelRequest

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
DB_PATH = os.path.join(BASE_DIR, "dashboard_data.db")
os.makedirs(TEMPLATES_DIR, exist_ok=True)

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "2026")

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
        return jsonify({"error": "ভুল Admin Password! সঠিক পাসওয়ার্ড (2026) দিন।"}), 401
    return None


def add_log(level: str, msg: str):
    timestamp = time.strftime("%I:%M:%S %p")
    state["logs"].append({"time": timestamp, "level": level, "msg": msg})
    if len(state["logs"]) > 400:
        state["logs"].pop(0)


def safe_name(filename: str) -> str:
    base = os.path.basename(filename)
    if base.endswith(".session"):
        base = base[:-8]
    return re.sub(r"[^A-Za-z0-9_.-]", "_", base)


def normalize_target(raw: str) -> str:
    t = raw.strip()
    if t.startswith("https://t.me/"):
        t = t.replace("https://t.me/", "").split("/")[0]
    elif t.startswith("http://t.me/"):
        t = t.replace("http://t.me/", "").split("/")[0]
    if t and not t.startswith("@"):
        t = "@" + t
    return t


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
        r = requests.put(f"{fb_url}/{path}.json", json=payload, timeout=12)
        return r.status_code in (200, 204)
    except Exception:
        return False


def fb_get(path: str):
    fb_url = get_firebase_url()
    if not fb_url:
        return None
    try:
        r = requests.get(f"{fb_url}/{path}.json", timeout=12)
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
        r = requests.delete(f"{fb_url}/{path}.json", timeout=12)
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


def save_template_to_db(html_content: str):
    sqlite_set_setting("index_html", html_content)
    html_path = os.path.join(TEMPLATES_DIR, "index.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    fb_put("template", {"index_html": html_content})


def load_template_from_db() -> str:
    fb_tpl = fb_get("template")
    if isinstance(fb_tpl, dict) and fb_tpl.get("index_html"):
        html_content = fb_tpl["index_html"]
        sqlite_set_setting("index_html", html_content)
        with open(os.path.join(TEMPLATES_DIR, "index.html"), "w", encoding="utf-8") as f:
            f.write(html_content)
        return html_content

    local_sq = sqlite_get_setting("index_html", "")
    if local_sq:
        return local_sq

    html_path = os.path.join(TEMPLATES_DIR, "index.html")
    if os.path.exists(html_path):
        with open(html_path, "r", encoding="utf-8") as f:
            return f.read()
    return ""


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


def get_all_session_names() -> list[str]:
    names = set()
    fb_sessions = fb_get("sessions")
    if isinstance(fb_sessions, dict):
        conn = sqlite3.connect(DB_PATH)
        for k, v in fb_sessions.items():
            clean_k = safe_name(k)
            if clean_k and isinstance(v, dict) and v.get("b64"):
                names.add(clean_k)
                conn.execute(
                    "INSERT OR REPLACE INTO sessions (name, b64_data) VALUES (?, ?)",
                    (clean_k, v["b64"]),
                )
        conn.commit()
        conn.close()

    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT name FROM sessions").fetchall()
    conn.close()
    for (n,) in rows:
        names.add(n)

    return sorted(names)


def get_session_bytes(name: str) -> bytes | None:
    fb_item = fb_get(f"sessions/{name}")
    if isinstance(fb_item, dict) and fb_item.get("b64"):
        return base64.b64decode(fb_item["b64"].encode("utf-8"))

    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT b64_data FROM sessions WHERE name = ?", (name,)).fetchone()
    conn.close()
    if row and row[0]:
        return base64.b64decode(row[0].encode("utf-8"))
    return None


@app.route("/")
def index():
    load_template_from_db()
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
        return jsonify({"error": "সঠিক সংখ্যাযুক্ত API_ID এবং API_HASH দিন।"}), 400

    save_config_to_db(api_id, api_hash, firebase_url)
    add_log("OK", "API Config ও Firebase Database সেটিং সেভ হয়েছে।")
    return jsonify({"status": "saved"})


@app.route("/api/admin/template", methods=["GET", "POST"])
def admin_template():
    err = require_admin()
    if err:
        return err

    if request.method == "GET":
        return jsonify({"html": load_template_from_db()})

    data = request.get_json(silent=True) or {}
    html_content = data.get("html", "")
    if not html_content.strip():
        return jsonify({"error": "HTML কনটেন্ট খালি রাখা যাবে না।"}), 400

    save_template_to_db(html_content)
    add_log("OK", "index.html Firebase ও লোকাল DB-তে সেভ হয়েছে।")
    return jsonify({"status": "updated"})


@app.route("/api/admin/upload-session", methods=["POST"])
def upload_session():
    err = require_admin()
    if err:
        return err

    if "file" not in request.files:
        return jsonify({"error": "কোনো ফাইল সিলেক্ট করা হয়নি।"}), 400

    up_file = request.files["file"]
    if not up_file.filename:
        return jsonify({"error": "ফাইলের নাম পাওয়া যায়নি।"}), 400

    clean_name = safe_name(up_file.filename)
    if not clean_name:
        return jsonify({"error": "অকার্যকর ফাইলের নাম।"}), 400

    raw_bytes = up_file.read()
    if not raw_bytes:
        return jsonify({"error": "খালি ফাইল আপলোড করা যাবে না।"}), 400

    save_session_to_db(clean_name, raw_bytes)
    add_log("OK", f"সেশন Firebase DB-তে সেভ হয়েছে: {clean_name}.session")
    return jsonify({"status": "uploaded", "session": clean_name})


@app.route("/api/admin/delete-session/<name>", methods=["DELETE"])
def delete_session(name: str):
    err = require_admin()
    if err:
        return err

    clean_name = safe_name(name)
    delete_session_from_db(clean_name)
    add_log("INF", f"Database থেকে সেশন ডিলিট হয়েছে: {clean_name}.session")
    return jsonify({"status": "deleted"})


@app.route("/api/accounts", methods=["GET"])
def get_accounts():
    return jsonify({"accounts": get_all_session_names()})


async def process_session(session_name: str, module_code: str, targets: list[str], api_id: int, api_hash: str) -> bool:
    session_bytes = get_session_bytes(session_name)
    if not session_bytes:
        add_log("ERR", f"[{session_name}] Database-এ সেশন ডেটা পাওয়া যায়নি।")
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

        me = await client.get_me()
        username_str = f"@{me.username}" if me.username else "no_username"
        add_log("INF", f"[{session_name}] Connected as {me.first_name or 'User'} ({username_str})")

        if module_code == "M13":
            await client.send_message("SpamBot", "/start")
            await asyncio.sleep(2)
            msgs = await client.get_messages("SpamBot", limit=1)
            reply = msgs[0].text.splitlines()[0] if msgs and msgs[0].text else "No reply"
            add_log("OK", f"[{session_name}] SpamBot: {reply}")
            return True

        if module_code == "M4":
            if not targets:
                add_log("ERR", f"[{session_name}] No target group/channel provided for M4.")
                return False
            for raw_t in targets:
                clean_t = normalize_target(raw_t)
                entity = await client.get_entity(clean_t)
                await client(JoinChannelRequest(entity))
                add_log("OK", f"[{session_name}] Joined {clean_t}")
                await asyncio.sleep(1.5)
            return True

        if module_code == "M15":
            prem = getattr(me, "premium", False)
            add_log("OK", f"[{session_name}] ID: {me.id} | Phone: {me.phone or 'hidden'} | Premium: {prem}")
            return True

        add_log("OK", f"[{session_name}] Account valid & active (ID: {me.id})")
        return True

    except Exception as exc:
        add_log("ERR", f"[{session_name}] Error: {exc}")
        return False
    finally:
        if client.is_connected():
            await client.disconnect()
        for fn in os.listdir(tmp_dir):
            try:
                os.remove(os.path.join(tmp_dir, fn))
            except Exception:
                pass
        try:
            os.rmdir(tmp_dir)
        except Exception:
            pass


def worker_loop(accounts: list[str], module_code: str, targets: list[str], delay: float, api_id: int, api_hash: str):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        for idx, acc in enumerate(accounts):
            if state["stop_requested"]:
                add_log("INF", "🛑 Execution stopped by user.")
                break

            ok = loop.run_until_complete(process_session(acc, module_code, targets, api_id, api_hash))
            state["processed"] += 1
            if ok:
                state["success"] += 1
            else:
                state["failed"] += 1

            if idx < len(accounts) - 1 and not state["stop_requested"]:
                time.sleep(delay)
    finally:
        loop.close()
        state["running"] = False
        add_log("OK", f"🏁 Finished — Success: {state['success']} | Failed: {state['failed']}")


@app.route("/api/start", methods=["POST"])
def api_start():
    if state["running"]:
        return jsonify({"error": "A task is already running."}), 400

    cfg = load_config_from_db()
    api_id_str = str(cfg.get("api_id", "")).strip()
    api_hash = str(cfg.get("api_hash", "")).strip()

    if not api_id_str.isdigit() or not api_hash:
        return jsonify({"error": "আগে Admin Panel থেকে API_ID এবং API_HASH সেভ করুন।"}), 400

    payload = request.get_json(silent=True) or {}
    accounts = payload.get("accounts") or []
    module_code = payload.get("module") or "M9"
    targets = payload.get("targets") or []
    try:
        delay = max(1.0, float(payload.get("delay", 2)))
    except (TypeError, ValueError):
        delay = 2.0

    if not accounts:
        return jsonify({"error": "No accounts selected."}), 400

    state.update({
        "running": True,
        "stop_requested": False,
        "processed": 0,
        "success": 0,
        "failed": 0,
        "total": len(accounts),
        "logs": [],
    })

    add_log("INF", f"▶️ Starting {module_code} on {len(accounts)} account(s)...")
    threading.Thread(
        target=worker_loop,
        args=(accounts, module_code, targets, delay, int(api_id_str), api_hash),
        daemon=True,
    ).start()

    return jsonify({"status": "started"})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    state["stop_requested"] = True
    return jsonify({"status": "stopping"})


@app.route("/api/status", methods=["GET"])
def api_status():
    return jsonify(state)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
