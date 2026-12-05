import asyncio
import os
import random
import re
import threading
import time
from flask import Flask, jsonify, redirect, render_template_string, url_for, request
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
    ("dont_like", "Мне это не нравится"),
    ("child_abuse", "Жестокое обращение с детьми"),
    ("violence", "Насилие"),
    ("illegal_weapons", "Нелегальные товары — Оружие"),
    ("illegal_drugs", "Нелегальные товары — Наркотики"),
    ("fake_docs", "Нелегальные товары — Поддельные документы"),
    ("counterfeit_money", "Нелегальные товары — Фальшивые деньги"),
    ("illegal_other", "Нелегальные товары — Другое"),
    ("adult_csam", "Неприемлемый контент для взрослых — Дети"),
    ("non_consensual", "Контент для взрослых без согласия"),
    ("spam", "Спам"),
    ("scam", "Мошенничество / Фейковый аккаунт"),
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


def get_sessions_list(payload: dict) -> list[str]:
    raw_sessions = (payload.get("sessions") or "").strip()
    if raw_sessions:
        sessions = [line.strip() for line in raw_sessions.splitlines() if line.strip()]
        with STATE_LOCK:
            STATE["saved_sessions"] = sessions
        db_put("sessions", sessions)
        return sessions

    with STATE_LOCK:
        if STATE["saved_sessions"]:
            return list(STATE["saved_sessions"])

    env_sessions = os.environ.get("TG_SESSIONS") or os.environ.get("TG_SESSION_STRING") or ""
    return [line.strip() for line in env_sessions.splitlines() if line.strip()]


async def execute_report_for_account(session_str: str, idx: int, api_id: int, api_hash: str, payload: dict):
    client = TelegramClient(StringSession(session_str), api_id, api_hash)
    delay_min = float(payload.get("delay_min", 1) or 0)
    delay_max = float(payload.get("delay_max", 5) or delay_min)
    max_flood_wait = int(payload.get("max_flood_wait", 500) or 500)

    try:
        await client.connect()
        if not await client.is_user_authorized():
            add_log(f"Аккаунт #{idx}: сессия не авторизована", persist=True)
            with STATE_LOCK:
                STATE["stats"]["failed"] += 1
            return

        me = await client.get_me()
        ident_label = getattr(me, "username", None) or me.id
        add_log(f"Аккаунт #{idx} ({ident_label}): подключен", persist=True)

        if payload.get("mode") == "check_sessions":
            with STATE_LOCK:
                STATE["stats"]["sent"] += 1
            add_log(f"Аккаунт #{idx}: сессия действительна (id={me.id})", persist=True)
            return

        raw_links = [line.strip() for line in (payload.get("links") or "").splitlines() if line.strip()]
        targets = [p for p in (parse_target_link(l) for l in raw_links) if p]
        reasons = payload.get("reasons") or ["other"]
        message_text = (payload.get("message") or "")[:100]
        msg_mode = payload.get("msg_mode", "last")
        recent_count = int(payload.get("recent_count", 20) or 20)
        option_bytes = (",".join(reasons)).encode("utf-8")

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
                entity = await client.get_input_entity(peer)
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
                with STATE_LOCK:
                    STATE["stats"]["sent"] += 1
                add_log(f"Аккаунт #{idx}: жалоба отправлена на {peer} (сообщения={msg_ids or 'профиль/чат'})", persist=True)
            except FloodWaitError as fw:
                if fw.seconds > max_flood_wait:
                    with STATE_LOCK:
                        STATE["stats"]["skipped_flood"] += 1
                    add_log(
                        f"Аккаунт #{idx}: FloodWait {fw.seconds}с > лимита ({max_flood_wait}с), остановка",
                        persist=True,
                    )
                    break
                add_log(f"Аккаунт #{idx}: FloodWait {fw.seconds}с, ожидание...", persist=True)
                await asyncio.sleep(fw.seconds + 1)
            except Exception as exc:
                with STATE_LOCK:
                    STATE["stats"]["failed"] += 1
                add_log(f"Аккаунт #{idx}: ошибка жалобы на {peer} -> {exc}", persist=True)

            if delay_max > 0:
                await asyncio.sleep(random.uniform(delay_min, delay_max))

    except FloodWaitError as fw:
        with STATE_LOCK:
            STATE["stats"]["skipped_flood"] += 1
        add_log(f"Аккаунт #{idx}: FloodWait {fw.seconds}с", persist=True)
    except Exception as exc:
        with STATE_LOCK:
            STATE["stats"]["failed"] += 1
        add_log(f"Аккаунт #{idx}: ошибка -> {exc}", persist=True)
    finally:
        await client.disconnect()


def run_batch_job(payload: dict):
    try:
        api_id_raw = os.environ.get("TG_API_ID", "").strip()
        api_hash = os.environ.get("TG_API_HASH", "").strip()
        if not api_id_raw.isdigit() or not api_hash:
            add_log("Ошибка: не заданы TG_API_ID или TG_API_HASH в переменных окружения", persist=True)
            return

        api_id = int(api_id_raw)
        sessions = get_sessions_list(payload)
        if not sessions:
            add_log("Ошибка: не найдены строки сессий в форме, Firebase или окружении", persist=True)
            return

        threads = max(1, min(5, int(payload.get("threads", 1) or 1)))
        start_delay_min = float(payload.get("start_delay_min", 0.5) or 0)
        start_delay_max = float(payload.get("start_delay_max", 2) or start_delay_min)

        clean_config = {
            "links": payload.get("links", ""),
            "reasons": payload.get("reasons") or [],
            "message": (payload.get("message") or "")[:100],
            "msg_mode": payload.get("msg_mode", "last"),
            "recent_count": int(payload.get("recent_count", 20) or 20),
            "delay_min": float(payload.get("delay_min", 1) or 0),
            "delay_max": float(payload.get("delay_max", 10) or 1),
            "max_flood_wait": int(payload.get("max_flood_wait", 500) or 500),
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

        add_log(f"Запуск задачи на аккаунтах: {len(sessions)}, потоков: {threads}", persist=True)

        async def runner():
            sem = asyncio.Semaphore(threads)

            async def guarded(i, s):
                async with sem:
                    sw = random.uniform(start_delay_min, start_delay_max)
                    if sw > 0 and not STATE["stop_requested"]:
                        await asyncio.sleep(sw)
                    if STATE["stop_requested"]:
                        return
                    await execute_report_for_account(s, i, api_id, api_hash, payload)

            tasks = [asyncio.create_task(guarded(idx + 1, s)) for idx, s in enumerate(sessions)]
            await asyncio.gather(*tasks)

        asyncio.run(runner())
        add_log("Задача завершена.", persist=True)
    finally:
        with STATE_LOCK:
            STATE["running"] = False
            STATE["stop_requested"] = False
        sync_runtime_to_db()


load_initial_from_db()


DASHBOARD_HTML = """
<!doctype html>
<html lang="ru">
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Telegram Репортер — Панель управления</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0; background: #071212; color: #d8ece8;
      font-family: 'Segoe UI', Arial, sans-serif; font-size: 13px;
    }
    .topbar {
      height: 44px; background: #091817; border-bottom: 1px solid #13312d;
      display: flex; align-items: center; justify-content: space-between; padding: 0 14px;
    }
    .topbar-left { display: flex; align-items: center; gap: 10px; font-weight: 600; color: #ecfdf5; }
    .badge {
      background: rgba(16, 185, 129, 0.15); border: 1px solid rgba(16, 185, 129, 0.4);
      color: #34d399; padding: 2px 8px; border-radius: 999px; font-size: 11px;
    }
    .topbar-right { font-size: 12px; color: #8cb3ac; }
    .layout { display: grid; grid-template-columns: 1fr 1.15fr; min-height: calc(100vh - 44px); }
    .left-pane { padding: 12px; border-right: 1px solid #13312d; overflow-y: auto; }
    .right-pane { padding: 12px; display: flex; flex-direction: column; gap: 10px; }
    .panel {
      background: #0a1b1a; border: 1px solid #143632; border-radius: 7px; padding: 10px; margin-bottom: 10px;
    }
    .panel-title { font-size: 12px; font-weight: 600; color: #a7f3d0; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center; }
    .reason-list {
      max-height: 165px; overflow-y: auto; background: #061111; border: 1px solid #122d29;
      border-radius: 5px; padding: 6px 8px; display: flex; flex-direction: column; gap: 5px;
    }
    .reason-item { display: flex; align-items: center; gap: 7px; color: #cfe7e2; font-size: 12px; cursor: pointer; }
    .reason-item input { accent-color: #10b981; margin: 0; }
    textarea, input[type="text"], input[type="number"], select {
      width: 100%; background: #061111; color: #ecfdf5; border: 1px solid #173e39;
      border-radius: 5px; padding: 7px 9px; font-size: 12px; outline: none; margin-bottom: 6px;
    }
    textarea:focus, input:focus, select:focus { border-color: #10b981; }
    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .sub-lbl { font-size: 11px; color: #8cb3ac; margin-bottom: 3px; display: block; }
    .control-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 6px; }
    .btn-go {
      background: #059669; color: #fff; border: none; border-radius: 5px;
      padding: 8px 12px; font-weight: 600; cursor: pointer; font-size: 12px;
    }
    .btn-go:hover { background: #10b981; }
    .btn-halt {
      background: #7f1d1d; color: #fecaca; border: 1px solid #b91c1c; border-radius: 5px;
      padding: 8px 12px; font-weight: 600; cursor: pointer; font-size: 12px;
    }
    .btn-halt:hover { background: #991b1b; }
    .btn-mini {
      background: #0f2c29; color: #a7f3d0; border: 1px solid #1b4d46;
      border-radius: 4px; padding: 3px 8px; font-size: 11px; cursor: pointer;
    }
    .stats-bar {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px;
      background: #061111; border: 1px solid #122d29; border-radius: 6px; padding: 8px;
    }
    .stat-cell { text-align: center; }
    .stat-num { font-size: 15px; font-weight: 700; color: #34d399; }
    .stat-lbl { font-size: 10px; color: #7ca39c; }
    pre#logs {
      margin: 0; background: #050e0e; border: 1px solid #13312d; border-radius: 6px;
      padding: 10px; color: #6ee7b7; font-size: 11px; overflow-y: auto; line-height: 1.45;
      flex: 1; min-height: 240px; max-height: 380px;
    }
    .hint { font-size: 11px; color: #789e97; line-height: 1.45; }
    @media (max-width: 900px) {
      .layout { grid-template-columns: 1fr; }
      .left-pane { border-right: none; border-bottom: 1px solid #13312d; }
    }
  </style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-left">
      <span>[777] - Telegram Репортер</span>
      <span class="badge">БД: Firebase</span>
      <span id="jobBadge" class="badge">{{ "РАБОТАЕТ" if running else "ОЖИДАНИЕ" }}</span>
    </div>
    <div class="topbar-right">
      <span>Прямой доступ</span>
    </div>
  </div>

  <div class="layout">
    <main class="left-pane">
      <div class="panel">
        <div class="panel-title">
          <span>Причины жалобы</span>
          <button type="button" class="btn-mini" onclick="toggleAllReasons()">Выбрать / Снять все</button>
        </div>
        <div class="reason-list">
          {% set selected_reasons = cfg.get("reasons", []) %}
          {% for key, title in reasons %}
            <label class="reason-item">
              <input type="checkbox" class="reason-cb" value="{{ key }}" {% if key in selected_reasons %}checked{% endif %}>
              <span>{{ title }}</span>
            </label>
          {% endfor %}
        </div>
      </div>

      <div class="panel">
        <div class="panel-title"><span>Текст жалобы (необязательно, до 100 символов, спинтакс)</span></div>
        <input id="message" type="text" maxlength="100" value="{{ cfg.get('message', '') }}" placeholder="{Спам|Фейковый канал|Мошенничество}">
      </div>

      <div class="panel">
        <div class="panel-title"><span>Если ссылка на конкретный пост/сообщение не указана</span></div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Режим выбора</span>
            <select id="msg_mode">
              <option value="last" {% if cfg.get("msg_mode", "last") == "last" %}selected{% endif %}>Последнее сообщение</option>
              <option value="recent" {% if cfg.get("msg_mode") == "recent" %}selected{% endif %}>Последние N сообщений</option>
            </select>
          </div>
          <div>
            <span class="sub-lbl">Макс. последних сообщений (N)</span>
            <input id="recent_count" type="number" min="1" max="100" value="{{ cfg.get('recent_count', 20) }}">
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-title"><span>Сохраненные сессии (Firebase)</span></div>
        <textarea id="sessions" rows="4" placeholder="Вставьте StringSession Telethon, по одной на строку">{{ saved_sessions_text }}</textarea>
        <div class="control-row">
          <button type="button" class="btn-go" onclick="saveSessions()">Сохранить сессии</button>
          <button type="button" class="btn-mini" onclick="startJob('check_sessions')">Проверить сессии</button>
        </div>
        <div class="hint" id="saveStatus" style="margin-top:6px;">Сохранено сессий в Firebase: {{ saved_session_count }}</div>
      </div>

      <div class="panel">
        <div class="panel-title"><span>Задержки и FloodWait</span></div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Мин. задержка (сек)</span>
            <input id="delay_min" type="number" step="0.5" value="{{ cfg.get('delay_min', 1) }}">
          </div>
          <div>
            <span class="sub-lbl">Макс. задержка (сек)</span>
            <input id="delay_max" type="number" step="0.5" value="{{ cfg.get('delay_max', 10) }}">
          </div>
        </div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Макс. FloodWait (сек)</span>
            <input id="max_flood_wait" type="number" value="{{ cfg.get('max_flood_wait', 500) }}">
          </div>
          <div>
            <span class="sub-lbl">Потоки (1-5)</span>
            <input id="threads" type="number" min="1" max="5" value="{{ cfg.get('threads', 1) }}">
          </div>
        </div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Старт аккаунта мин. (сек)</span>
            <input id="start_delay_min" type="number" step="0.5" value="{{ cfg.get('start_delay_min', 0.5) }}">
          </div>
          <div>
            <span class="sub-lbl">Старт аккаунта макс. (сек)</span>
            <input id="start_delay_max" type="number" step="0.5" value="{{ cfg.get('start_delay_max', 2) }}">
          </div>
        </div>
        <div class="control-row">
          <button type="button" class="btn-go" onclick="startJob('report')">Запустить задачу</button>
          <button type="button" class="btn-halt" onclick="stopJob()">Остановить</button>
        </div>
      </div>
    </main>

    <section class="right-pane">
      <div class="panel" style="margin-bottom:0;">
        <div class="panel-title"><span>Целевые ссылки</span></div>
        <textarea id="links" rows="4" placeholder="https://t.me/channel_name/123&#10;https://t.me/c/1234567890/12&#10;https://t.me/username">{{ cfg.get("links", "") }}</textarea>
      </div>

      <div class="stats-bar">
        <div class="stat-cell">
          <div class="stat-num" id="stSent">{{ stats.sent }}</div>
          <div class="stat-lbl">Отправлено</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stFail" style="color:#f87171;">{{ stats.failed }}</div>
          <div class="stat-lbl">Ошибки</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stFlood" style="color:#fbbf24;">{{ stats.skipped_flood }}</div>
          <div class="stat-lbl">Пропуск Flood</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stSessions" style="color:#38bdf8;">{{ saved_session_count }}</div>
          <div class="stat-lbl">Сессии</div>
        </div>
      </div>

      <div class="panel" style="flex:1; display:flex; flex-direction:column; margin-bottom:0;">
        <div class="panel-title">
          <span>Действия и логи</span>
          <button type="button" class="btn-mini" onclick="clearLogs()">Очистить</button>
        </div>
        <pre id="logs"></pre>
      </div>
    </section>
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
    ? 'Сохранено сессий в Firebase: ' + data.count
    : 'Не удалось сохранить сессии.';
  document.getElementById('stSessions').textContent = data.count || 0;
  pollStatus();
}

async function startJob(modeName) {
  const reasons = Array.from(document.querySelectorAll('.reason-cb:checked')).map(c => c.value);
  const body = {
    mode: modeName || 'report',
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
  document.getElementById('jobBadge').textContent = data.running ? 'РАБОТАЕТ' : 'ОЖИДАНИЕ';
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


@app.route("/login", methods=["GET", "POST"])
def login_page():
    return redirect(url_for("index"))


@app.route("/logout")
def logout_page():
    return redirect(url_for("index"))


@app.route("/")
def index():
    with STATE_LOCK:
        saved_list = list(STATE["saved_sessions"])
        cfg = dict(STATE["last_config"])
        stats = dict(STATE["stats"])
        running = STATE["running"]

    return render_template_string(
        DASHBOARD_HTML,
        running=running,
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
    add_log(f"Сохранено сессий в Firebase: {len(sessions)}", persist=True)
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
    add_log("Запрошена остановка...", persist=True)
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
