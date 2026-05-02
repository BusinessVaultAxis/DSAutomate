from __future__ import annotations

import threading

from flask import Blueprint, jsonify

from db import load_monitor_rows, clear_monitor_alert
from routes import context

bp = Blueprint("monitor", __name__)


@bp.route("/api/monitor", methods=["GET"])
def monitor_list():
    """Return all monitored SKUs with their latest check status."""
    rows = load_monitor_rows()
    return jsonify({"monitors": rows}), 200


@bp.route("/api/monitor/<sku>/dismiss", methods=["POST"])
def monitor_dismiss(sku: str):
    """Dismiss/clear an alert for a specific SKU."""
    clear_monitor_alert(sku)
    return jsonify({"dismissed": True}), 200


@bp.route("/api/monitor/run", methods=["POST"])
def monitor_run_now():
    """Trigger an immediate monitor check in the background."""
    def _run():
        try:
            if context.run_monitor_check:
                context.run_monitor_check()
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"started": True}), 200
