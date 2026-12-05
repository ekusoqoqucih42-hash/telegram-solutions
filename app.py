import asyncio
import os
import random
import re
import threading
import time
from flask import Flask, jsonify, render_template_string, request
import requests
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl import functions, types

app = Flask(__name__)

FIREBASE_DB_URL = (
    os.environ.get(
        "FIREBASE_DB_URL",
        "https://my-solutions-124d4-default-rtdb.asia-southeast1.firebasedatabase.app",
    )
    .strip()
    .rstrip("/")
)
FIREBASE_ROOT = "solutions_dashboard"

STATE = {
    "running": False,
    "stop_requested": False,
    "logs": [],
    "stats": {"sent": 0, "failed": 0, "skipped_flood": 0},
    "saved_sessions": [],
    "last_config": {},
}
STATE_LOCK = threading.Lock()

REASON_OPTIONS = [
    ("spam", "Spam"),
    ("violence", "Violence"),
    ("pornography", "Pornography"),
    ("child_abuse", "Child Abuse"),
    ("copyright", "Copyright"),
    ("fake_account", "Fake Account / Scam"),
    ("illegal_goods", "Illegal Goods"),
    ("other", "Other"),
]


def db_url(path: str) -> str:
    clean_path = path.strip("/")
    return f"{FIREBASE_DB_URL}/{FIREBASE_ROOT}/{clean_path}.json"


def db_get(path: str):
    if not FIREBASE_DB_URL:
        return None
    try:
        resp = requests.get(db_url(path), timeout=8)
        if resp.ok:
            return resp.json()
    except Exception:
        pass
    return None


def db_put(path: str, data):
    if not FIREBASE_DB_URL:
        return False
    try:
        resp = requests.put(db_url(path), json=data, timeout=8)
        return resp.ok
    except Exception:
        return False


def sync_runtime_to_db():
    with STATE_LOCK:
        payload = {
            "logs": STATE["logs"][-200:],
            "stats": dict(STATE["stats"]),
            "updated_at": int(time.time()),
        }
    db_put("runtime", payload)


def load_initial_from_db():
    saved = db_get("sessions")
    cfg = db_get("config")
    runtime = db_get("runtime")
    with STATE_LOCK:
        if isinstance(saved, list):
            STATE["saved_sessions"] = [str(s).strip() for s in saved if str(s).strip()]
        elif isinstance(saved, dict):
            STATE["saved_sessions"] = [str(v).strip() for v in saved.values() if str(v).strip()]

        if isinstance(cfg, dict):
            STATE["last_config"] = cfg

        if isinstance(runtime, dict):
            if isinstance(runtime.get("logs"), list):
                STATE["logs"] = [str(x) for x in runtime["logs"][-400:]]
            if isinstance(runtime.get("stats"), dict):
                STATE["stats"] = {
                    "sent": int(runtime["stats"].get("sent", 0) or 0),
                    "failed": int(runtime["stats"].get("failed", 0) or 0),
                    "skipped_flood": int(runtime["stats"].get("skipped_flood", 0) or 0),
                }


def add_log(msg: str, persist: bool = False):
    ts = time.strftime("%H:%M:%S")
    with STATE_LOCK:
        STATE["logs"].append(f"[{ts}] {msg}")
        if len(STATE["logs"]) > 400:
            STATE["logs"] = STATE["logs"][-400:]
    if persist:
        sync_runtime_to_db()


def apply_spintax(text: str) -> str:
    pattern = re.compile(r"\{([^{}]+)\}")
    while True:
        match = pattern.search(text)
        if not match:
            break
        choices = match.group(1).split("|")
        text = text[: match.start()] + random.choice(choices) + text[match.end() :]
    return text.strip()[:100]


def parse_target_link(raw_link: str):
    link = raw_link.strip()
    if not link:
        return None
    clean = re.sub(r"^https?://", "", link).strip("/")
    parts = clean.split("/")
    if not parts or ("t.me" not in parts[0] and not parts[0].endswith("t.me")):
        return {"peer": link, "msg_id": None}

    if len(parts) >= 3 and parts[1] == "c" and parts[2].isdigit():
        channel_id = int("-100" + parts[2])
        msg_id = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else None
        return {"peer": channel_id, "msg_id": msg_id}

    username = parts[1].lstrip("@") if len(parts) >= 2 else None
    msg_id = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else None
    return {"peer": username, "msg_id": msg_id}


def build_report_option(reasons: list[str]) -> bytes:
    joined = ",".join(reasons) if reasons else "other"
    return joined.encode("utf-8")


async def send_single_report(
    client: TelegramClient,
    peer,
    msg_ids: list[int],
    reasons: list[str],
    message_text: str,
):
    entity = await client.get_input_entity(peer)
    option_bytes = build_report_option(reasons)
    final_msg = apply_spintax(message_text) if message_text else ""

    if msg_ids:
        await client(
            functions.messages.ReportRequest(
                peer=entity,
                id=msg_ids,
                option=option_bytes,
                message=final_msg,
            )
        )
    else:
        await client(
            functions.account.ReportPeerRequest(
                peer=entity,
                reason=types.InputReportReasonOther(),
                message=final_msg or ",".join(reasons),
            )
        )


async def worker_account(
    session_str: str,
    idx: int,
    api_id: int,
    api_hash: str,
    targets: list[dict],
    reasons: list[str],
    message_text: str,
    msg_mode: str,
    recent_count: int,
    delay_min: float,
    delay_max: float,
    max_flood_wait: int,
    start_delay_min: float,
    start_delay_max: float,
):
    start_wait = random.uniform(start_delay_min, start_delay_max)
    if start_wait > 0:
        add_log(f"Account #{idx}: waiting {start_wait:.1f}s before start")
        await asyncio.sleep(start_wait)

    if STATE["stop_requested"]:
        return

    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            add_log(f"Account #{idx}: session not authorized", persist=True)
            return

        add_log(f"Account #{idx}: connected", persist=True)

        for t in targets:
            if STATE["stop_requested"]:
                break

            peer = t["peer"]
            msg_ids = []

            if t["msg_id"] is not None:
                msg_ids = [t["msg_id"]]
            elif msg_mode == "last":
                async for m in client.iter_messages(peer, limit=1):
                    msg_ids = [m.id]
            elif msg_mode == "recent":
                fetched = []
                async for m in client.iter_messages(peer, limit=max(1, recent_count)):
                    fetched.append(m.id)
                msg_ids = fetched

            try:
                await send_single_report(client, peer, msg_ids, reasons, message_text)
                with STATE_LOCK:
                    STATE["stats"]["sent"] += 1
                add_log(f"Account #{idx}: reported {peer} (msgs={msg_ids or 'peer'})", persist=True)
            except FloodWaitError as fw:
                if fw.seconds > max_flood_wait:
                    with STATE_LOCK:
                        STATE["stats"]["skipped_flood"] += 1
                    add_log(
                        f"Account #{idx}: FloodWait {fw.seconds}s > max ({max_flood_wait}s), stopping account",
                        persist=True,
                    )
                    break
                add_log(f"Account #{idx}: FloodWait {fw.seconds}s, sleeping...", persist=True)
                await asyncio.sleep(fw.seconds + 1)
            except Exception as exc:
                with STATE_LOCK:
                    STATE["stats"]["failed"] += 1
                add_log(f"Account #{idx}: error on {peer} -> {exc}", persist=True)

            if STATE["stop_requested"]:
                break

            step_delay = random.uniform(delay_min, delay_max)
            if step_delay > 0:
                await asyncio.sleep(step_delay)

    except Exception as exc:
        add_log(f"Account #{idx}: connection error -> {exc}", persist=True)
    finally:
        await client.disconnect()
        add_log(f"Account #{idx}: disconnected", persist=True)


def run_batch_job(payload: dict):
    try:
        api_id_raw = os.environ.get("TG_API_ID", "").strip()
        api_hash = os.environ.get("TG_API_HASH", "").strip()
        if not api_id_raw.isdigit() or not api_hash:
            add_log("Error: TG_API_ID or TG_API_HASH missing in Environment Variables", persist=True)
            return

        api_id = int(api_id_raw)
        raw_sessions = (payload.get("sessions") or "").strip()
        if raw_sessions:
            sessions = [line.strip() for line in raw_sessions.splitlines() if line.strip()]
            with STATE_LOCK:
                STATE["saved_sessions"] = sessions
            db_put("sessions", sessions)
        else:
            with STATE_LOCK:
                sessions = list(STATE["saved_sessions"])
            if not sessions:
                env_sessions = os.environ.get("TG_SESSIONS") or os.environ.get("TG_SESSION_STRING") or ""
                sessions = [line.strip() for line in env_sessions.splitlines() if line.strip()]

        if not sessions:
            add_log("Error: No session string found in form, Firebase, or Environment", persist=True)
            return

        raw_links = [line.strip() for line in (payload.get("links") or "").splitlines() if line.strip()]
        targets = [p for p in (parse_target_link(l) for l in raw_links) if p]
        if not targets:
            add_log("Error: No valid target links provided", persist=True)
            return

        reasons = payload.get("reasons") or ["other"]
        message_text = (payload.get("message") or "")[:100]
        msg_mode = payload.get("msg_mode", "last")
        recent_count = int(payload.get("recent_count", 20) or 20)
        delay_min = float(payload.get("delay_min", 2) or 0)
        delay_max = float(payload.get("delay_max", 5) or delay_min)
        max_flood_wait = int(payload.get("max_flood_wait", 120) or 120)
        threads = max(1, min(5, int(payload.get("threads", 1) or 1)))
        start_delay_min = float(payload.get("start_delay_min", 1) or 0)
        start_delay_max = float(payload.get("start_delay_max", 3) or start_delay_min)

        clean_config = {
            "links": "\n".join(raw_links),
            "reasons": reasons,
            "message": message_text,
            "msg_mode": msg_mode,
            "recent_count": recent_count,
            "delay_min": delay_min,
            "delay_max": delay_max,
            "max_flood_wait": max_flood_wait,
            "threads": threads,
            "start_delay_min": start_delay_min,
            "start_delay_max": start_delay_max,
        }
        with STATE_LOCK:
            STATE["last_config"] = clean_config
            STATE["running"] = True
            STATE["stop_requested"] = False
            STATE["stats"] = {"sent": 0, "failed": 0, "skipped_flood": 0}
        db_put("config", clean_config)

        add_log(
            f"Starting job: {len(sessions)} account(s), {len(targets)} target(s), threads={threads}",
            persist=True,
        )

        async def runner():
            sem = asyncio.Semaphore(threads)

            async def guarded(i, s):
                async with sem:
                    await worker_account(
                        s,
                        i,
                        api_id,
                        api_hash,
                        targets,
                        reasons,
                        message_text,
                        msg_mode,
                        recent_count,
                        delay_min,
                        delay_max,
                        max_flood_wait,
                        start_delay_min,
                        start_delay_max,
                    )

            tasks = [asyncio.create_task(guarded(idx + 1, s)) for idx, s in enumerate(sessions)]
            await asyncio.gather(*tasks)

        asyncio.run(runner())
        add_log("Job finished.", persist=True)
    finally:
        with STATE_LOCK:
            STATE["running"] = False
            STATE["stop_requested"] = False
        sync_runtime_to_db()


load_initial_from_db()


HTML_PAGE = """
<!doctype html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Telegram Service Dashboard</title>
  <style>
    body { font-family: Arial, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 16px; }
    .card { max-width: 720px; margin: 0 auto; background: #1e293b; padding: 18px; border-radius: 12px; }
    h2 { margin-top: 0; }
    .status-box { background: #0f172a; padding: 12px; border-radius: 8px; margin-bottom: 14px; font-size: 14px; line-height: 1.6; }
    label { display: block; margin: 10px 0 4px; font-weight: bold; font-size: 13px; }
    textarea, input, select { width: 100%; box-sizing: border-box; padding: 8px; border-radius: 6px; border: 1px solid #334155; background: #0f172a; color: #f8fafc; }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .reasons { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; background: #0f172a; padding: 10px; border-radius: 8px; }
    .reasons label { margin: 0; font-weight: normal; }
    .btns { display: flex; gap: 8px; margin-top: 14px; flex-wrap: wrap; }
    button { padding: 10px 14px; border: none; border-radius: 8px; cursor: pointer; font-weight: bold; }
    .btn-start { background: #16a34a; color: white; }
    .btn-stop { background: #dc2626; color: white; }
    .btn-save { background: #2563eb; color: white; }
    .btn-clear { background: #475569; color: white; }
    .hint { font-size: 12px; color: #94a3b8; margin-top: 4px; }
    pre { background: #020617; color: #86efac; padding: 12px; border-radius: 8px; height: 220px; overflow-y: auto; font-size: 12px; }
  </style>
</head>
<body>
  <div class="card">
    <h2>Telegram Service Dashboard</h2>
    <div class="status-box">
      Service Status: <strong style="color:#22c55e;">RUNNING</strong> | Job: <strong id="jobState">{{ "RUNNING" if running else "IDLE" }}</strong> | DB: <strong style="color:#38bdf8;">Firebase</strong><br>
      TG_API_ID: <strong>{{ "SET" if has_api_id else "MISSING" }}</strong> |
      TG_API_HASH: <strong>{{ "SET" if has_api_hash else "MISSING" }}</strong> |
      TG_SESSION: <strong>{{ "SET (" ~ saved_session_count ~ ")" if saved_session_count > 0 or has_env_session else "NOT SET" }}</strong><br>
      Sent: <span id="stSent">{{ stats.sent }}</span> | Failed: <span id="stFail">{{ stats.failed }}</span> | FloodSkipped: <span id="stFlood">{{ stats.skipped_flood }}</span>
    </div>

    <label>Links (one per line: user, channel, chat, or message link)</label>
    <textarea id="links" rows="3" placeholder="https://t.me/channel_name/123&#10;https://t.me/username">{{ cfg.get("links", "") }}</textarea>

    <label>Reasons <button type="button" onclick="toggleAllReasons()" style="padding:2px 8px;font-size:11px;margin-left:6px;">Select All</button></label>
    <div class="reasons">
      {% set selected_reasons = cfg.get("reasons", []) %}
      {% for key, title in reasons %}
        <label><input type="checkbox" class="reason-cb" value="{{ key }}" {% if key in selected_reasons %}checked{% endif %}> {{ title }}</label>
      {% endfor %}
    </div>

    <label>Message (optional, max 100 chars, supports {spintax|variants})</label>
    <input id="message" maxlength="100" value="{{ cfg.get('message', '') }}" placeholder="{Spamming|Fake channel|Scam activity}">

    <div class="row">
      <div>
        <label>When no message link is given</label>
        <select id="msg_mode">
          <option value="last" {% if cfg.get("msg_mode", "last") == "last" %}selected{% endif %}>Last message</option>
          <option value="recent" {% if cfg.get("msg_mode") == "recent" %}selected{% endif %}>Recent N messages</option>
        </select>
      </div>
      <div>
        <label>Recent message count (N)</label>
        <input id="recent_count" type="number" value="{{ cfg.get('recent_count', 20) }}" min="1" max="100">
      </div>
    </div>

    <div class="row">
      <div>
        <label>Delay Min (sec)</label>
        <input id="delay_min" type="number" step="0.5" value="{{ cfg.get('delay_min', 2) }}">
      </div>
      <div>
        <label>Delay Max (sec)</label>
        <input id="delay_max" type="number" step="0.5" value="{{ cfg.get('delay_max', 5) }}">
      </div>
    </div>

    <div class="row">
      <div>
        <label>Max FloodWait (sec)</label>
        <input id="max_flood_wait" type="number" value="{{ cfg.get('max_flood_wait', 120) }}">
      </div>
      <div>
        <label>Threads (1-5)</label>
        <input id="threads" type="number" value="{{ cfg.get('threads', 1) }}" min="1" max="5">
      </div>
    </div>

    <div class="row">
      <div>
        <label>Account Start Delay Min (sec)</label>
        <input id="start_delay_min" type="number" step="0.5" value="{{ cfg.get('start_delay_min', 1) }}">
      </div>
      <div>
        <label>Account Start Delay Max (sec)</label>
        <input id="start_delay_max" type="number" step="0.5" value="{{ cfg.get('start_delay_max', 3) }}">
      </div>
    </div>

    <label>Session Strings (one per line, saved in Firebase)</label>
    <textarea id="sessions" rows="2" placeholder="Paste session string(s) and click Save Sessions">{{ saved_sessions_text }}</textarea>
    <div class="hint" id="saveStatus">Saved sessions in Firebase: {{ saved_session_count }}</div>

    <div class="btns">
      <button class="btn-start" onclick="startJob()">Start</button>
      <button class="btn-stop" onclick="stopJob()">Stop</button>
      <button class="btn-save" type="button" onclick="saveSessions()">Save Sessions</button>
      <button class="btn-clear" onclick="clearLogs()">Clear Logs</button>
    </div>

    <label>Logs</label>
    <pre id="logs"></pre>
  </div>

<script>
function toggleAllReasons() {
  const cbs = document.querySelectorAll('.reason-cb');
  const allChecked = Array.from(cbs).every(c => c.checked);
  cbs.forEach(c => c.checked = !allChecked);
}

async function saveSessions() {
  const sessionsText = document.getElementById('sessions').value;
  const res = await fetch('/api/save-sessions', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ sessions: sessionsText })
  });
  const data = await res.json();
  document.getElementById('saveStatus').textContent = data.ok
    ? 'Saved ' + data.count + ' session(s) to Firebase.'
    : 'Failed to save sessions.';
  pollStatus();
}

async function startJob() {
  const reasons = Array.from(document.querySelectorAll('.reason-cb:checked')).map(c => c.value);
  const body = {
    links: document.getElementById('links').value,
    reasons,
    message: document.getElementById('message').value,
    msg_mode: document.getElementById('msg_mode').value,
    recent_count: document.getElementById('recent_count').value,
    delay_min: document.getElementById('delay_min').value,
    delay_max: document.getElementById('delay_max').value,
    max_flood_wait: document.getElementById('max_flood_wait').value,
    threads: document.getElementById('threads').value,
    start_delay_min: document.getElementById('start_delay_min').value,
    start_delay_max: document.getElementById('start_delay_max').value,
    sessions: document.getElementById('sessions').value,
  };
  await fetch('/api/start', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body) });
  pollStatus();
}

async function stopJob() {
  await fetch('/api/stop', { method: 'POST' });
  pollStatus();
}

async function clearLogs() {
  await fetch('/api/clear', { method: 'POST' });
  pollStatus();
}

async function pollStatus() {
  const res = await fetch('/api/status');
  const data = await res.json();
  document.getElementById('jobState').textContent = data.running ? 'RUNNING' : 'IDLE';
  document.getElementById('stSent').textContent = data.stats.sent;
  document.getElementById('stFail').textContent = data.stats.failed;
  document.getElementById('stFlood').textContent = data.stats.skipped_flood;
  const logEl = document.getElementById('logs');
  logEl.textContent = data.logs.join('\n');
  logEl.scrollTop = logEl.scrollHeight;
}

setInterval(pollStatus, 2000);
pollStatus();
</script>
</body>
</html>
"""


@app.route("/")
def index():
    with STATE_LOCK:
        saved_list = list(STATE["saved_sessions"])
        cfg = dict(STATE["last_config"])
        stats = dict(STATE["stats"])
        running = STATE["running"]

    has_env_session = bool(
        os.environ.get("TG_SESSIONS", "").strip() or os.environ.get("TG_SESSION_STRING", "").strip()
    )
    return render_template_string(
        HTML_PAGE,
        running=running,
        has_api_id=bool(os.environ.get("TG_API_ID", "").strip()),
        has_api_hash=bool(os.environ.get("TG_API_HASH", "").strip()),
        has_env_session=has_env_session,
        saved_session_count=len(saved_list),
        saved_sessions_text="\n".join(saved_list),
        cfg=cfg,
        stats=stats,
        reasons=REASON_OPTIONS,
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok", "running": STATE["running"]})


@app.route("/api/save-sessions", methods=["POST"])
def api_save_sessions():
    payload = request.get_json(force=True, silent=True) or {}
    raw = str(payload.get("sessions") or "")
    sessions = [line.strip() for line in raw.splitlines() if line.strip()]
    ok = db_put("sessions", sessions)
    with STATE_LOCK:
        STATE["saved_sessions"] = sessions
    add_log(f"Saved {len(sessions)} session(s) to Firebase", persist=True)
    return jsonify({"ok": ok, "count": len(sessions)})


@app.route("/api/start", methods=["POST"])
def api_start():
    if STATE["running"]:
        return jsonify({"ok": False, "error": "Already running"}), 400
    payload = request.get_json(force=True, silent=True) or {}
    t = threading.Thread(target=run_batch_job, args=(payload,), daemon=True)
    t.start()
    return jsonify({"ok": True})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    with STATE_LOCK:
        STATE["stop_requested"] = True
    add_log("Stop requested...", persist=True)
    return jsonify({"ok": True})


@app.route("/api/clear", methods=["POST"])
def api_clear():
    with STATE_LOCK:
        STATE["logs"] = []
    sync_runtime_to_db()
    return jsonify({"ok": True})


@app.route("/api/status")
def api_status():
    with STATE_LOCK:
        return jsonify({
            "running": STATE["running"],
            "logs": list(STATE["logs"]),
            "stats": dict(STATE["stats"]),
        })
