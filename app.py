from flask import Flask, render_template, request, redirect, url_for
from datetime import datetime, timedelta
import RPi.GPIO as GPIO
import json
#import datetime
import os
import time

LOG_PATH = "watering_log.json"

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


# Konfiguration laden/speichern
def load_config():
    try:
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)
    except Exception as e:
        print("Fehler beim Laden der config.json:", e)
        return {
            "auto_mode": True,
            "watering_duration": 10,
            "active_from": "06:00",
            "active_until": "20:00"
        }
# Speichere Konfiguration
def save_config(config):
    with open(CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=4)

# Statusdatei laden/speichern (z. B. letzte Bewässerung)
def load_status():
    if os.path.exists(STATUS_PATH):
        with open(STATUS_PATH, "r") as f:
            return json.load(f)
    else:
        return {"last_watering": None}

def save_status(status):
    with open(STATUS_PATH, "w") as f:
        json.dump(status, f, indent=4)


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
            GPIO.output(RELAY_PIN, GPIO.HIGH)
            status["last_watering"] = datetime.now().isoformat()

        elif "manual_off" in request.form:
            GPIO.output(RELAY_PIN, GPIO.LOW)
            status["last_watering"] = None

        save_config(config)
        save_status(status)
        return redirect(url_for("index"))

    # Automatikbetrieb
    if config.get("auto_mode", True):
        now = datetime.now()
        sensor_dry = GPIO.input(SENSOR_PIN) == GPIO.HIGH

        if sensor_dry and is_within_time_window(config["active_from"], config["active_until"]):
            if not get_valve_state():
                GPIO.output(RELAY_PIN, GPIO.HIGH)
                status["last_watering"] = now.isoformat()
                save_status(status)
        else:
            if get_valve_state():
                last = status.get("last_watering")
                if not last:
                    GPIO.output(RELAY_PIN, GPIO.LOW)
                    save_status(status)
                else:
                    start = datetime.fromisoformat(last)
                    duration = timedelta(seconds=config.get("watering_duration", 10))
                    if now - start >= duration:
                        GPIO.output(RELAY_PIN, GPIO.LOW)
                        status["last_watering"] = None
                        save_status(status)

    return render_template(
        "index.html",
        config=config,
        valve_state="EIN" if get_valve_state() else "AUS",
        sensor_status="TROCKEN" if GPIO.input(SENSOR_PIN) == GPIO.HIGH else "FEUCHT",
        last_watering=status.get("last_watering"),
        datetime=datetime
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=6050)
