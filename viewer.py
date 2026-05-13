#!/usr/bin/env python3
"""
Standalone web viewer for WireMock Cloud request logs.

Reads all JSONL files from the configured logs directory and serves them
through a simple browser UI that mirrors the WireMock Cloud request log.

Usage
-----
    python viewer.py                  # http://localhost:5001
    PORT=8080 python viewer.py        # custom port

The viewer honours the same WMC_OUTPUT_DIR env var (and .env file) as the
scraper, so no extra configuration is needed.
"""

import json
import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, send_from_directory

load_dotenv()

OUTPUT_DIR = Path(os.environ.get("WMC_OUTPUT_DIR", "./logs"))
PORT = int(os.environ.get("PORT", 5001))

app = Flask(__name__, static_folder="static", static_url_path="/static")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/api/logs")
def api_logs():
    """Return all log entries across every JSONL file, newest-first."""
    entries: list[dict] = []
    for path in sorted(OUTPUT_DIR.glob("requests-*.jsonl")):
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass

    entries.sort(key=lambda e: e["request"].get("loggedDate", 0), reverse=True)
    return jsonify(entries)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print(f"Request log viewer → http://localhost:{PORT}")
    print(f"Reading logs from  → {OUTPUT_DIR.resolve()}")
    app.run(debug=True, port=PORT)
