from flask import Flask, render_template, request, redirect, url_for
from datetime import datetime, timedelta
import RPi.GPIO as GPIO
import json
import os
import threading
import time
import fcntl
import sys

app = Flask(__name__)
CONFIG_PATH = "config.json"

STATUS_PATH = "status.json"

# GPIO Setup
RELAY_PIN = 17      # BCM-Pin für das Relais
SENSOR_PIN = 27     # BCM-Pin für digitalen Feuchtigkeitssensor

GPIO.setmode(GPIO.BCM)
GPIO.setwarnings(False)
GPIO.setup(RELAY_PIN, GPIO.OUT, initial=GPIO.LOW)  # normal: LOW = AUS
GPIO.setup(SENSOR_PIN, GPIO.IN)

CHECK_INTERVAL = 30          # Sekunden zwischen zwei Automatik-Prüfungen
MAX_WATERING_SECONDS = 3600  # harte Obergrenze für eine einzelne Bewässerung
DEFAULT_CONFIG = {
    "auto_mode": True,
    "watering_duration": 10,
    "active_from": "06:00",
    "active_until": "20:00"
}

automation_lock = threading.Lock()


# JSON atomar schreiben (Temp-Datei + rename), damit bei Stromausfall
# keine halbgeschriebene Datei zurückbleibt
def atomic_write_json(path, data):
    tmp_path = path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f, indent=4)
    os.replace(tmp_path, path)


# Konfiguration laden/speichern
def load_config():
    try:
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)
    except Exception as e:
        print("Fehler beim Laden der config.json:", e)
        return dict(DEFAULT_CONFIG)

def save_config(config):
    atomic_write_json(CONFIG_PATH, config)

# Statusdatei laden/speichern (z. B. letzte Bewässerung)
def load_status():
    if os.path.exists(STATUS_PATH):
        try:
            with open(STATUS_PATH, "r") as f:
                return json.load(f)
        except Exception as e:
            print("Fehler beim Laden der status.json:", e)
    return {"last_watering": None}

def save_status(status):
    atomic_write_json(STATUS_PATH, status)


# Relaisstatus (Ventil EIN wenn GPIO HIGH)
def get_valve_state():
    return GPIO.input(RELAY_PIN) == GPIO.HIGH


# Zeitfenster prüfen
def is_within_time_window(start, end):
    now = datetime.now().time()
    start_t = datetime.strptime(start, "%H:%M").time()
    end_t = datetime.strptime(end, "%H:%M").time()
    if start_t <= end_t:
        return start_t <= now <= end_t
    else:
        return now >= start_t or now <= end_t


def watering_runtime(config):
    try:
        duration = int(config.get("watering_duration", 10))
    except (TypeError, ValueError):
        duration = 10
    return timedelta(seconds=max(1, min(duration, MAX_WATERING_SECONDS)))


def should_shut_off(status, config, now):
    last = status.get("last_watering")
    if not last:
        return True
    try:
        start = datetime.fromisoformat(last)
    except ValueError:
        return True
    if now < start:
        return True
    return now - start >= watering_runtime(config)


# Ein Durchlauf der Automatik (wird vom Hintergrund-Thread regelmäßig aufgerufen)
def automation_once():
    config = load_config()
    status = load_status()
    now = datetime.now()
    changed = False

    if not config.get("auto_mode", True):
        return

    sensor_dry = GPIO.input(SENSOR_PIN) == GPIO.HIGH
    in_window = is_within_time_window(
        config.get("active_from", "06:00"),
        config.get("active_until", "20:00")
    )

    if sensor_dry and in_window and not get_valve_state():
        GPIO.output(RELAY_PIN, GPIO.HIGH)
        status["last_watering"] = now.isoformat()
        changed = True
    elif get_valve_state() and should_shut_off(status, config, now):
        GPIO.output(RELAY_PIN, GPIO.LOW)
        status["last_watering"] = None
        changed = True

    if changed:
        save_status(status)


def run_automation_iteration():
    try:
        with automation_lock:
            automation_once()
    except Exception as e:
        print("Fehler im Automatik-Loop:", e)
        try:
            GPIO.output(RELAY_PIN, GPIO.LOW)
        except Exception:
            pass


def automation_loop():
    while True:
        run_automation_iteration()
        time.sleep(CHECK_INTERVAL)


@app.route("/", methods=["GET", "POST"])
def index():
    config = load_config()
    status = load_status()

    if request.method == "POST":
        if "toggle_mode" in request.form:
            config["auto_mode"] = not config.get("auto_mode", True)

        elif "set_duration" in request.form:
            try:
                duration = int(request.form.get("duration", 10))
            except (TypeError, ValueError):
                duration = 10
            config["watering_duration"] = max(1, min(3600, duration))

        elif "set_time" in request.form:
            try:
                datetime.strptime(request.form.get("from", ""), "%H:%M")
                active_from = request.form["from"]
            except (ValueError, KeyError):
                active_from = "06:00"
            try:
                datetime.strptime(request.form.get("until", ""), "%H:%M")
                active_until = request.form["until"]
            except (ValueError, KeyError):
                active_until = "20:00"
            config["active_from"] = active_from
            config["active_until"] = active_until
            config["auto_mode"] = True

        elif "manual_on" in request.form:
            with automation_lock:
                GPIO.output(RELAY_PIN, GPIO.HIGH)
                status["last_watering"] = datetime.now().isoformat()
                save_status(status)

        elif "manual_off" in request.form:
            with automation_lock:
                GPIO.output(RELAY_PIN, GPIO.LOW)
                status["last_watering"] = None
                save_status(status)

        save_config(config)
        if "manual_on" not in request.form and "manual_off" not in request.form:
            save_status(status)
        return redirect(url_for("index"))

    return render_template(
        "index.html",
        config=config,
        valve_state="EIN" if get_valve_state() else "AUS",
        sensor_status="TROCKEN" if GPIO.input(SENSOR_PIN) == GPIO.HIGH else "FEUCHT",
        last_watering=status.get("last_watering"),
        datetime=datetime
    )


if __name__ == "__main__":
    # Schutz vor Doppelstart (z. B. systemd + manuelles python3 app.py)
    lock_file = open("/tmp/bewaesserung.lock", "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Bewaesserung läuft bereits – zweiter Start wird beendet.")
        sys.exit(1)

    threading.Thread(target=automation_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=6050)
