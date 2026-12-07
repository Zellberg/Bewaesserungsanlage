"""Tests für app.py – laufen ohne Raspberry Pi (RPi.GPIO wird simuliert)."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from types import ModuleType


def install_fake_gpio():
    gpio = ModuleType("RPi.GPIO")

    gpio.BCM = "BCM"
    gpio.OUT = "OUT"
    gpio.IN = "IN"
    gpio.HIGH = 1
    gpio.LOW = 0

    state = {"relay": 0, "sensor": 0}

    gpio.setmode = lambda mode: None
    gpio.setwarnings = lambda flag: None

    def setup(pin, mode, initial=None):
        if mode == gpio.OUT:
            state["relay"] = initial if initial is not None else 0

    gpio.setup = setup
    gpio.output = lambda pin, value: state.__setitem__("relay", value)

    def inp(pin):
        return state["relay"] if pin == 17 else state["sensor"]

    gpio.input = inp
    gpio._state = state
    sys.modules["RPi"] = ModuleType("RPi")
    sys.modules["RPi.GPIO"] = gpio
    return gpio


class AppTestBase(unittest.TestCase):
    def setUp(self):
        self.gpio = install_fake_gpio()
        self.tmp = tempfile.mkdtemp()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp)

        with open("config.json", "w") as f:
            json.dump({
                "auto_mode": True,
                "watering_duration": 60,
                "active_from": "06:00",
                "active_until": "20:00",
            }, f)
        with open("status.json", "w") as f:
            json.dump({"last_watering": None}, f)

        repo = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, repo)
        import app
        importlib.reload(app)
        self.app = app
        self.client = app.app.test_client()

    def set_now(self, hour, minute=0):
        real_datetime = datetime

        class FakeDatetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                base = real_datetime.now()
                return cls(base.year, base.month, base.day, hour, minute)

        self.app.datetime = FakeDatetime
        self.addCleanup(setattr, self.app, "datetime", real_datetime)

    def tearDown(self):
        os.chdir(self.old_cwd)
        sys.modules.pop("RPi", None)
        sys.modules.pop("RPi.GPIO", None)


class TimeWindowTests(AppTestBase):
    def test_within_window(self):
        self.set_now(12)
        self.assertTrue(self.app.is_within_time_window("06:00", "23:59"))

    def test_outside_window(self):
        self.set_now(12)
        self.assertFalse(self.app.is_within_time_window("13:00", "14:00"))

    def test_overnight_window(self):
        self.set_now(3)
        self.assertTrue(self.app.is_within_time_window("22:00", "04:00"))

    def test_overnight_window_daytime(self):
        self.set_now(12)
        self.assertFalse(self.app.is_within_time_window("22:00", "04:00"))


class ManualControlTests(AppTestBase):
    def test_manual_on_off(self):
        self.client.post("/", data={"manual_on": "1"})
        self.assertEqual(self.gpio._state["relay"], 1)
        self.client.post("/", data={"manual_off": "1"})
        self.assertEqual(self.gpio._state["relay"], 0)


class SettingsTests(AppTestBase):
    def test_set_duration_valid(self):
        self.client.post("/", data={"set_duration": "1", "duration": "45"})
        with open("config.json") as f:
            self.assertEqual(json.load(f)["watering_duration"], 45)

    def test_set_duration_invalid_falls_back(self):
        self.client.post("/", data={"set_duration": "1", "duration": "abc"})
        with open("config.json") as f:
            self.assertEqual(json.load(f)["watering_duration"], 10)

    def test_set_duration_out_of_range_clamped(self):
        self.client.post("/", data={"set_duration": "1", "duration": "99999"})
        with open("config.json") as f:
            self.assertLessEqual(json.load(f)["watering_duration"], 3600)

    def test_set_time_activates_auto_mode(self):
        self.client.post("/", data={"toggle_mode": "1"})
        self.client.post("/", data={"set_time": "1", "from": "07:00", "until": "19:00"})
        with open("config.json") as f:
            cfg = json.load(f)
        self.assertTrue(cfg["auto_mode"])
        self.assertEqual(cfg["active_from"], "07:00")
        self.assertEqual(cfg["active_until"], "19:00")


class AutomaticTests(AppTestBase):
    def test_opens_valve_when_dry_in_window(self):
        self.set_now(12)
        self.gpio._state["sensor"] = 1  # TROCKEN
        self.client.get("/")
        self.assertEqual(self.gpio._state["relay"], 1)

    def test_no_valve_when_dry_outside_window(self):
        self.set_now(3)
        self.gpio._state["sensor"] = 1  # TROCKEN
        self.client.get("/")
        self.assertEqual(self.gpio._state["relay"], 0)

    def test_closes_valve_after_duration_elapsed(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0  # FEUCHT
        started = self.app.datetime.now() - timedelta(seconds=120)
        with open("status.json", "w") as f:
            json.dump({"last_watering": started.isoformat()}, f)
        self.client.get("/")
        self.assertEqual(self.gpio._state["relay"], 0)
        with open("status.json") as f:
            self.assertIsNone(json.load(f)["last_watering"])

    def test_keeps_valve_on_while_duration_running(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0
        with open("status.json", "w") as f:
            json.dump({"last_watering": self.app.datetime.now().isoformat()}, f)
        self.client.get("/")
        self.assertEqual(self.gpio._state["relay"], 1)

    def test_safety_shutoff_when_last_watering_missing(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0
        with open("status.json", "w") as f:
            json.dump({"last_watering": None}, f)
        self.client.get("/")
        self.assertEqual(self.gpio._state["relay"], 0)


if __name__ == "__main__":
    unittest.main()
