import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import preferences
import store


class SettingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        mock = patch.object(store, "ROOT", self.root)
        mock.start()
        self.addCleanup(mock.stop)
        self.path = self.root / "settings.json"

    def test_initial_and_legacy(self):
        self.assertEqual(preferences.read_settings(self.path)[0]["mode"], "手动测试")
        (self.root / "live-rate.txt").write_text("15")
        preferences.save_settings(self.path, {"slots": 6, "days": 3})
        cfg, _ = preferences.read_settings(self.path)
        self.assertEqual((cfg["speed"], cfg["slots"], cfg["days"]), (15, 6, 3))

    def test_safe_limits(self):
        preferences.save_settings(self.path, {"channels": 200, "speed": 99, "shop": "X", "days": False})
        self.assertEqual(preferences.read_settings(self.path)[0], preferences.DEFAULTS)
        self.path.write_text("{")
        self.assertTrue(preferences.read_settings(self.path)[1])

    def test_round_trip(self):
        cfg = dict(preferences.DEFAULTS, shop="CD2", mode="运营池对照", channels=3,
                   speed=9, limit=120, sample=200, tray=False)
        preferences.save_settings(self.path, cfg)
        self.assertEqual(preferences.read_settings(self.path), (cfg, ""))

    def test_invalid_connection_never_overwrites(self):
        cert = self.root / "i7.crt"
        cert.write_text("original")
        bad = self.root / "bad.pem"
        for data in ("not a cert", "-----BEGIN PRIVATE KEY-----"):
            bad.write_text(data)
            with self.assertRaises((ValueError, OSError)):
                preferences.configure("192.0.2.1", bad)
        self.assertEqual(cert.read_text(), "original")
        self.assertFalse((self.root / "server.txt").exists())
