"""
CAN Logger Fleet Backend — MVP
==============================
Single-file Python service that:
  1. Subscribes to MQTT topic 'fleet/telemetry' and stores incoming JSON in SQLite.
  2. Serves a Flask REST API + simple HTML dashboard for fleet managers.

Run:
    pip install flask paho-mqtt
    python backend.py
Then browse http://localhost:5000

For production:
  - Put behind Nginx + gunicorn
  - Replace SQLite with PostgreSQL or InfluxDB for time-series scale
  - Add JWT authentication on /api/*
  - Use TLS for MQTT (port 8883)
"""

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, request, render_template_string

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------
DB_PATH    = Path("fleet.db")
MQTT_HOST  = "localhost"
MQTT_PORT  = 1883
MQTT_TOPIC = "fleet/telemetry"
HTTP_PORT  = 5000

# ---------------------------------------------------------------------------
# DATABASE
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL,
    vehicle   TEXT NOT NULL,
    ts        TEXT NOT NULL,
    lat       REAL,
    lon       REAL,
    speed     INTEGER,
    rpm       INTEGER,
    coolant   INTEGER,
    fuel      INTEGER,
    boost     INTEGER,
    odo       INTEGER,
    dtc       INTEGER,
    harsh_acc INTEGER,
    harsh_brk INTEGER,
    idle_sec  INTEGER,
    received  TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_vehicle_ts ON telemetry(vehicle, ts);

CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle    TEXT NOT NULL,
    type       TEXT NOT NULL,
    message    TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    cleared    INTEGER DEFAULT 0
);
"""

_db_lock = threading.Lock()

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as conn:
        conn.executescript(SCHEMA)

# ---------------------------------------------------------------------------
# ALERT RULES — fuel-theft, overheating, harsh driving
# ---------------------------------------------------------------------------
def evaluate_alerts(row: dict):
    """Inspect a telemetry row, raise alerts in the DB."""
    v = row["vehicle"]
    fired = []

    if row.get("coolant", 0) > 105:
        fired.append(("OVERHEAT", f"Coolant {row['coolant']} °C"))

    if row.get("dtc", 0) > 0:
        fired.append(("DTC", f"{row['dtc']} active fault code(s)"))

    # Fuel theft heuristic: fuel drops >5 % while ignition off (speed=0, rpm=0)
    # Needs comparison against last sample — handled in compute_fuel_drop()
    drop = compute_fuel_drop(v, row)
    if drop and drop >= 5:
        fired.append(("FUEL_THEFT",
                      f"Fuel dropped {drop} % with engine off"))

    if row.get("ha", 0) > 0 and row.get("ha") % 5 == 0:
        fired.append(("HARSH_ACCEL", f"{row['ha']} harsh acceleration events"))
    if row.get("hb", 0) > 0 and row.get("hb") % 5 == 0:
        fired.append(("HARSH_BRAKE", f"{row['hb']} harsh braking events"))

    if fired:
        with _db_lock, db() as conn:
            for t, m in fired:
                conn.execute(
                    "INSERT INTO alerts(vehicle, type, message) VALUES (?,?,?)",
                    (v, t, m))

def compute_fuel_drop(vehicle, current):
    """Compare current fuel % to the last sample 10–60 minutes ago."""
    with db() as conn:
        cur = conn.execute(
            """SELECT fuel, rpm, speed FROM telemetry
               WHERE vehicle=? AND ts <= datetime('now','-10 minutes')
               ORDER BY ts DESC LIMIT 1""", (vehicle,))
        prev = cur.fetchone()
    if not prev:
        return None
    if current.get("rpm", 0) > 0 or current.get("spd", 0) > 0:
        return None  # engine running, normal consumption
    drop = (prev["fuel"] or 0) - (current.get("fuel", 0) or 0)
    return drop if drop > 0 else None

# ---------------------------------------------------------------------------
# MQTT INGEST
# ---------------------------------------------------------------------------
def on_connect(client, userdata, flags, rc):
    print(f"[MQTT] connected rc={rc}")
    client.subscribe(MQTT_TOPIC, qos=1)

def on_message(client, userdata, msg):
    try:
        data = json.loads(msg.payload.decode())
    except Exception as e:
        print(f"[MQTT] bad payload: {e}")
        return

    with _db_lock, db() as conn:
        conn.execute("""
            INSERT INTO telemetry
            (device_id, vehicle, ts, lat, lon, speed, rpm, coolant, fuel,
             boost, odo, dtc, harsh_acc, harsh_brk, idle_sec)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            data.get("device"), data.get("vehicle"), data.get("ts"),
            data.get("lat"),    data.get("lon"),    data.get("spd"),
            data.get("rpm"),    data.get("coolant"),data.get("fuel"),
            data.get("boost"),  data.get("odo"),    data.get("dtc"),
            data.get("ha"),     data.get("hb"),     data.get("idle"),
        ))
    evaluate_alerts(data)

def start_mqtt():
    c = mqtt.Client()
    c.on_connect = on_connect
    c.on_message = on_message
    c.connect(MQTT_HOST, MQTT_PORT, 60)
    c.loop_forever()

# ---------------------------------------------------------------------------
# REST + DASHBOARD
# ---------------------------------------------------------------------------
app = Flask(__name__)

@app.get("/api/vehicles")
def api_vehicles():
    with db() as conn:
        rows = conn.execute("""
            SELECT vehicle,
                   MAX(ts) AS last_seen,
                   (SELECT lat   FROM telemetry t2 WHERE t2.vehicle=t.vehicle ORDER BY ts DESC LIMIT 1) AS lat,
                   (SELECT lon   FROM telemetry t2 WHERE t2.vehicle=t.vehicle ORDER BY ts DESC LIMIT 1) AS lon,
                   (SELECT fuel  FROM telemetry t2 WHERE t2.vehicle=t.vehicle ORDER BY ts DESC LIMIT 1) AS fuel,
                   (SELECT speed FROM telemetry t2 WHERE t2.vehicle=t.vehicle ORDER BY ts DESC LIMIT 1) AS speed,
                   (SELECT dtc   FROM telemetry t2 WHERE t2.vehicle=t.vehicle ORDER BY ts DESC LIMIT 1) AS dtc
            FROM telemetry t GROUP BY vehicle
        """).fetchall()
    return jsonify([dict(r) for r in rows])

@app.get("/api/vehicle/<vid>")
def api_vehicle(vid):
    hours = int(request.args.get("h", 24))
    with db() as conn:
        rows = conn.execute("""
            SELECT * FROM telemetry
            WHERE vehicle=? AND ts >= datetime('now', ?)
            ORDER BY ts DESC LIMIT 5000
        """, (vid, f"-{hours} hours")).fetchall()
    return jsonify([dict(r) for r in rows])

@app.get("/api/alerts")
def api_alerts():
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM alerts WHERE cleared=0 ORDER BY id DESC LIMIT 100"
        ).fetchall()
    return jsonify([dict(r) for r in rows])

# Minimal embedded dashboard (no separate template files needed)
DASHBOARD = """<!doctype html>
<html><head><meta charset="utf-8"><title>Fleet Dashboard</title>
<style>
 body{font-family:system-ui,Arial;margin:0;background:#0f172a;color:#e2e8f0}
 header{background:#1e293b;padding:16px 24px;border-bottom:1px solid #334155}
 h1{margin:0;font-size:20px}
 main{padding:24px;display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:16px}
 .card{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:16px}
 .v{font-weight:600;font-size:18px;margin-bottom:8px}
 .row{display:flex;justify-content:space-between;font-size:14px;padding:4px 0;color:#94a3b8}
 .row b{color:#e2e8f0}
 .alert{background:#7f1d1d;color:#fef2f2;padding:6px 10px;border-radius:6px;font-size:12px;margin-top:8px;display:inline-block}
 .ok{color:#4ade80}
</style></head><body>
<header><h1>🚛 Fleet Telemetry Dashboard</h1></header>
<main id="grid">Loading…</main>
<script>
async function load(){
  const v = await (await fetch('/api/vehicles')).json();
  const a = await (await fetch('/api/alerts')).json();
  const alertsByV = {};
  a.forEach(x => (alertsByV[x.vehicle] = alertsByV[x.vehicle]||[]).push(x));
  document.getElementById('grid').innerHTML = v.map(r => `
    <div class="card">
      <div class="v">${r.vehicle}</div>
      <div class="row"><span>Last seen</span><b>${r.last_seen||'—'}</b></div>
      <div class="row"><span>Speed</span><b>${r.speed||0} km/h</b></div>
      <div class="row"><span>Fuel</span><b>${r.fuel||0} %</b></div>
      <div class="row"><span>DTC</span><b class="${r.dtc?'':'ok'}">${r.dtc||0}</b></div>
      <div class="row"><span>Location</span><b>${r.lat?.toFixed(4)||'—'}, ${r.lon?.toFixed(4)||'—'}</b></div>
      ${(alertsByV[r.vehicle]||[]).map(x=>`<span class="alert">${x.type}: ${x.message}</span>`).join(' ')}
    </div>`).join('');
}
load(); setInterval(load, 10000);
</script></body></html>
"""

@app.get("/")
def dashboard():
    return render_template_string(DASHBOARD)

# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    init_db()
    threading.Thread(target=start_mqtt, daemon=True).start()
    print(f"[HTTP] dashboard on http://0.0.0.0:{HTTP_PORT}")
    app.run(host="0.0.0.0", port=HTTP_PORT, debug=False)
