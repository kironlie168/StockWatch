import hashlib
import io
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.exceptions import InvalidSignature
import updater


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "updates"
        key = Ed25519PrivateKey.generate()
        self.enterContext(patch.object(updater, "PUBLIC", key.public_key().public_bytes_raw()))
        self.data = b"new release"
        n, sha = len(self.data), hashlib.sha256(self.data).hexdigest()
        sig = key.sign(updater.payload("3.10.0", n, sha))
        self.raw = json.dumps(dict(version="3.10.0", size=n, sha256=sha, signature=sig.hex())).encode()
        self.target = self.root / "盘点.exe"
        self.target.write_bytes(b"old")

    def prepare(self):
        with patch.object(updater, "urlopen", side_effect=[io.BytesIO(self.raw), io.BytesIO(self.data)]):
            self.assertEqual(updater.prepare(self.folder, "3.9.0"), "3.10.0")
        (self.folder / "install.exe").write_bytes(b"old")

    def test_current_or_older(self):
        for current in ["3.10.0", "4.0.0"]:
            with patch.object(updater, "urlopen", return_value=io.BytesIO(self.raw)) as get:
                self.assertIsNone(updater.prepare(self.folder, current))
                get.assert_called_once()

    def test_tamper(self):
        with self.assertRaises(InvalidSignature):
            updater.verify(self.raw.replace(b"3.10.0", b"3.11.0"))
        for data in (b"broken", self.data + b"!", b"x"*len(self.data)):
            with patch.object(updater, "urlopen", side_effect=[io.BytesIO(self.raw), io.BytesIO(data)]):
                with self.assertRaises(ValueError):
                    updater.prepare(self.folder, "3.9.0")
            self.assertFalse((self.folder / "pending.exe").exists())

    def test_install(self):
        self.prepare()
        with patch.object(updater, "child") as child:
            updater.install(self.folder, self.target, "3.9.0", True)
        self.assertEqual(self.target.read_bytes(), self.data)
        self.assertEqual((self.folder / "previous.exe").read_bytes(), b"old")
        child.assert_called_with([str(self.target), "--tray"])

    def test_rollback(self):
        self.prepare()
        with patch.object(updater, "child", side_effect=[OSError(), None]) as child:
            with self.assertRaises(OSError):
                updater.install(self.folder, self.target, "3.9.0", False)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertTrue((self.folder / "failed").exists())
        child.assert_called_with([str(self.target)])

    def test_changed_after_download(self):
        self.prepare()
        (self.folder / "pending.exe").write_bytes(b"bad")
        with patch.object(updater, "child"):
            with self.assertRaises(ValueError):
                updater.install(self.folder, self.target, "3.9.0", False)
        self.assertEqual(self.target.read_bytes(), b"old")

    def test_idle_countdown(self):
        import desk, store
        app = desk.QApplication.instance() or desk.QApplication([])
        with patch.object(desk, "DATA", self.root), patch.object(desk, "UPDATES", self.folder):
            w = desk.Window(store.History(":memory:"))
            w.update_result("3.10.0")
            with patch.object(w, "apply_update") as apply:
                for flag in ["active", "busy", "managing", "closing"]:
                    setattr(w, flag, True)
                    w.update_after = 0
                    w.update_tick()
                    self.assertIsNone(w.update_after)
                    setattr(w, flag, False)
                w.text.setPlainText("ASIN")
                w.update_tick()
                self.assertIsNone(w.update_after)
                w.text.clear()
                w.cfg["auto_update"] = False
                w.update_tick()
                self.assertIsNone(w.update_after)
                w.cfg["auto_update"] = True
                w.update_tick()
                self.assertIsNotNone(w.update_after)
                apply.assert_not_called()
                w.update_after = 0
                w.update_tick()
                apply.assert_called_once()
            w.close()
