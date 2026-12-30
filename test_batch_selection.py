"""Desktop batch selection regression tests. No CD requests or browser."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

import desk
import store


class BatchSelection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = desk.QApplication.instance() or desk.QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for mock in (patch.object(desk, "DATA", Path(tmp.name)),
                     patch.object(desk.preferences, "connected", return_value=True),
                     patch.object(desk.QMessageBox, "question", return_value=desk.QMessageBox.Yes)):
            mock.start()
            self.addCleanup(mock.stop)
        self.db = store.History(":memory:")
        self.win = desk.Window(self.db)
        self.addCleanup(self.win.close)

    def run_job(self, mode):
        w = self.win
        w.mode.setCurrentIndex(mode)
        with patch.object(desk.live, "execute", new=AsyncMock(return_value="ok")) as live, \
             patch.object(desk.runner, "execute", new=AsyncMock(return_value="ok")) as local:
            w.begin()
            w.thread.join(3)
            w.tick()
            expected, other = (live, local) if mode == 2 else (local, live)
            expected.assert_awaited_once()
            other.assert_not_called()
            self.assertEqual(expected.await_args.args[0], self.db.jobs()[0][0])
            self.assertEqual(w.j, self.db.jobs()[0][0])

    def test_first_live_and_next_live(self):
        self.assertIsNone(self.win.j)
        self.win.live_slots.setValue(2)
        self.win.live_rpm.setValue(15)
        self.run_job(2)
        self.assertEqual(self.win.parameters["rpm"], 15)
        self.assertEqual(self.win.parameters["slots"], 2)
        first = self.win.j
        self.win.live_shop.setCurrentText("CD2")
        self.run_job(2)
        self.assertNotEqual(self.win.j, first)
        self.assertEqual(self.win.parameters["shop"], "CD2")
        self.win.reload(first)
        self.assertEqual(self.win.j, first)
        self.win.reload()
        self.assertEqual(self.win.parameters["shop"], "CD2")

    def test_manual_then_live(self):
        self.win.text.setPlainText("B000000001")
        self.run_job(0)
        self.run_job(2)

    def test_missing(self):
        with self.assertRaises(ValueError):
            self.db.config(None)
        with self.assertRaises(ValueError):
            self.win.reload(999)
        self.win.start()
        self.assertFalse(self.win.active)

    def test_gear_changes_both_fields(self):
        win = self.win
        for i, (rpm, slots) in enumerate([(10, 1), (15, 2), (18, 2), (22, 3)]):
            win.gear.setCurrentIndex(i)
            self.assertEqual((win.live_rpm.value(), win.live_slots.value()), (rpm, slots))
        win.live_slots.setValue(2)
        self.assertEqual(win.gear.currentText(), "自定义")
