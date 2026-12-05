import os
from flask import Flask, jsonify, render_template_string

app = Flask(__name__)

HTML_PAGE = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Telegram Cloud Dashboard</title>
  <style>
    body { background:#0c100f; color:#dce6e3; font-family:sans-serif; padding:24px; }
    .card { background:#141b19; border:1px solid #222e2b; border-radius:8px; padding:18px; max-width:720px; margin:auto; }
    .ok { color:#00d48f; font-weight:700; }
    .warn { color:#f59e0b; font-weight:700; }
  </style>
</head>
<body>
  <div class="card">
    <h2>Telegram Service Dashboard</h2>
    <p>Service Status: <span class="ok">RUNNING</span></p>
    <p>TG_API_ID: <span class="{{ 'ok' if has_api_id else 'warn' }}">{{ 'SET' if has_api_id else 'MISSING' }}</span></p>
    <p>TG_API_HASH: <span class="{{ 'ok' if has_api_hash else 'warn' }}">{{ 'SET' if has_api_hash else 'MISSING' }}</span></p>
    <p>TG_SESSION_STRING: <span class="{{ 'ok' if has_session else 'warn' }}">{{ 'SET' if has_session else 'NOT SET' }}</span></p>
  </div>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(
        HTML_PAGE,
        has_api_id=bool(os.environ.get("TG_API_ID")),
        has_api_hash=bool(os.environ.get("TG_API_HASH")),
        has_session=bool(os.environ.get("TG_SESSION_STRING")),
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok"})
