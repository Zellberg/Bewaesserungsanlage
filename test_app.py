"""Tests für app.py – laufen ohne Raspberry Pi (RPi.GPIO wird simuliert)."""
import importlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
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

    def tearDown(self):
        os.chdir(self.old_cwd)
        sys.modules.pop("RPi", None)
        sys.modules.pop("RPi.GPIO", None)

    def set_now(self, hour, minute=0):
        real_datetime = datetime

        class FakeDatetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                base = real_datetime.now()
                return cls(base.year, base.month, base.day, hour, minute)

        self.app.datetime = FakeDatetime
        self.addCleanup(setattr, self.app, "datetime", real_datetime)

    def read_json(self, path):
        with open(path) as f:
            return json.load(f)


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

    def test_manual_on_is_bounded_by_automation(self):
        self.set_now(12)
        self.client.post("/", data={"manual_on": "1"})
        started = self.read_json("status.json")["last_watering"]
        start = datetime.fromisoformat(started)
        with open("status.json", "w") as f:
            json.dump({"last_watering": (start - timedelta(seconds=120)).isoformat()}, f)
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)


class SettingsTests(AppTestBase):
    def test_set_duration_valid(self):
        self.client.post("/", data={"set_duration": "1", "duration": "45"})
        self.assertEqual(self.read_json("config.json")["watering_duration"], 45)

    def test_set_duration_invalid_falls_back(self):
        self.client.post("/", data={"set_duration": "1", "duration": "abc"})
        self.assertEqual(self.read_json("config.json")["watering_duration"], 10)

    def test_set_duration_out_of_range_clamped(self):
        self.client.post("/", data={"set_duration": "1", "duration": "99999"})
        self.assertLessEqual(self.read_json("config.json")["watering_duration"], 3600)

    def test_set_time_activates_auto_mode(self):
        self.client.post("/", data={"toggle_mode": "1"})
        self.client.post("/", data={"set_time": "1", "from": "07:00", "until": "19:00"})
        cfg = self.read_json("config.json")
        self.assertTrue(cfg["auto_mode"])
        self.assertEqual(cfg["active_from"], "07:00")
        self.assertEqual(cfg["active_until"], "19:00")

    def test_corrupt_config_falls_back_to_default(self):
        with open("config.json", "w") as f:
            f.write("{kaputt")
        self.assertEqual(self.app.load_config()["watering_duration"], 10)

    def test_corrupt_status_falls_back(self):
        with open("status.json", "w") as f:
            f.write("{kaputt")
        self.assertEqual(self.app.load_status(), {"last_watering": None})


class AutomaticTests(AppTestBase):
    def test_opens_valve_when_dry_in_window(self):
        self.set_now(12)
        self.gpio._state["sensor"] = 1  # TROCKEN
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 1)

    def test_no_valve_when_dry_outside_window(self):
        self.set_now(3)
        self.gpio._state["sensor"] = 1  # TROCKEN
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)

    def test_no_valve_when_wet_in_window(self):
        self.set_now(12)
        self.gpio._state["sensor"] = 0  # FEUCHT
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)

    def test_automation_inactive_in_manual_mode(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 1  # TROCKEN
        self.client.post("/", data={"toggle_mode": "1"})  # auto_mode -> False
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 1)

    def test_closes_valve_after_duration_elapsed(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0  # FEUCHT
        started = self.app.datetime.now() - timedelta(seconds=120)
        with open("status.json", "w") as f:
            json.dump({"last_watering": started.isoformat()}, f)
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)
        self.assertIsNone(self.read_json("status.json")["last_watering"])

    def test_keeps_valve_on_while_duration_running(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0
        started = self.app.datetime.now()
        with open("status.json", "w") as f:
            json.dump({"last_watering": started.isoformat()}, f)
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 1)

    def test_safety_shutoff_when_last_watering_missing(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0
        with open("status.json", "w") as f:
            json.dump({"last_watering": None}, f)
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)

    def test_safety_shutoff_on_corrupt_timestamp(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0
        with open("status.json", "w") as f:
            json.dump({"last_watering": "kein-datum"}, f)
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)

    def test_safety_shutoff_on_future_timestamp(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0
        started = self.app.datetime.now() + timedelta(hours=5)
        with open("status.json", "w") as f:
            json.dump({"last_watering": started.isoformat()}, f)
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)

    def test_max_watering_duration_cap(self):
        self.set_now(12)
        self.gpio._state["relay"] = 1
        self.gpio._state["sensor"] = 0
        with open("config.json", "w") as f:
            json.dump({
                "auto_mode": True,
                "watering_duration": 99999,
                "active_from": "06:00",
                "active_until": "20:00",
            }, f)
        started = self.app.datetime.now() - timedelta(seconds=3601)
        with open("status.json", "w") as f:
            json.dump({"last_watering": started.isoformat()}, f)
        self.app.automation_once()
        self.assertEqual(self.gpio._state["relay"], 0)

    def test_fail_safe_closes_valve_on_exception(self):
        self.gpio._state["relay"] = 1

        def boom():
            raise RuntimeError("Testfehler")

        with mock.patch.object(self.app, "load_config", side_effect=boom):
            self.app.run_automation_iteration()
        self.assertEqual(self.gpio._state["relay"], 0)


if __name__ == "__main__":
    unittest.main()
