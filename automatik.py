import RPi.GPIO as GPIO
import json
import time
import os
from datetime import datetime, timedelta

CONFIG_PATH = "config.json"
STATUS_PATH = "status.json"

RELAY_PIN = 17
SENSOR_PIN = 27

GPIO.setmode(GPIO.BCM)
GPIO.setwarnings(False)
GPIO.setup(RELAY_PIN, GPIO.OUT, initial=GPIO.LOW)
GPIO.setup(SENSOR_PIN, GPIO.IN)

def load_config():
    try:
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)
    except:
        return {
            "auto_mode": True,
            "watering_duration": 10,
            "active_from": "06:00",
            "active_until": "20:00"
        }

def save_status(status):
    with open(STATUS_PATH, "w") as f:
        json.dump(status, f, indent=4)

def load_status():
    if os.path.exists(STATUS_PATH):
        with open(STATUS_PATH, "r") as f:
            return json.load(f)
    else:
        return {"last_watering": None}

def get_valve_state():
    return GPIO.input(RELAY_PIN) == GPIO.HIGH

def is_within_time_window(start, end):
    now = datetime.now().time()
    start_t = datetime.strptime(start, "%H:%M").time()
    end_t = datetime.strptime(end, "%H:%M").time()
    if start_t <= end_t:
        return start_t <= now <= end_t
    else:
        return now >= start_t or now <= end_t

def main_loop():
    while True:
        config = load_config()
        status = load_status()
        now = datetime.now()
        sensor_dry = GPIO.input(SENSOR_PIN) == GPIO.HIGH

        if config.get("auto_mode", True):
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
        time.sleep(30)  # alle 30 Sekunden prüfen

if __name__ == "__main__":
    main_loop()
