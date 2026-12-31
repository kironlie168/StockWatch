import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
import desk, store
from device_agent import validate_config


class Device(unittest.TestCase):
    def test_reject_invalid(self):
        for k,v in [('slots',7),('rpm',23),('limit',-1),('shop','other'),('rpm',True)]:
            with self.assertRaises(ValueError):
                validate_config(dict(dict(slots=3,rpm=22,shop='CD1',limit=0),**{k:v}))

    def test_attributes(self):
        app = desk.QApplication.instance() or desk.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(desk,"DATA",Path(folder)), patch.object(
                desk.live,"execute",new=AsyncMock(return_value="已停止 · 0")):
            w = desk.Window(store.History(":memory:"))
            c = dict(shop="CD2",slots=1,rpm=10,limit=0,kind="attributes")
            with self.assertRaises(ValueError):
                validate_config(dict(c,slots=2))
            original = w.cfg["channels"],w.cfg["speed"]
            self.assertEqual(w.agent.apply(dict(action="start",config=c,session=w.agent.session,job=0)), "已执行")
            w.thread.join()
            self.assertEqual(w.agent.snapshot()["config"], c)
            w.tick()
            w.mode.setCurrentIndex(2)
            self.assertEqual((w.live_slots.value(),w.live_rpm.value()),original)
            w.close()

    def test_control(self):
        app = desk.QApplication.instance() or desk.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(desk,'DATA',Path(folder)), patch.object(
                desk.live,'execute',new=AsyncMock(return_value="已停止 · 0")):
            w = desk.Window(store.History(":memory:"))
            agent = w.agent
            c = dict(shop='CD2', slots=3,rpm=22,limit=0)
            def send(action):
                return agent.apply(dict(action=action,config=c,session=agent.session,job=w.j or 0))
            self.assertEqual(send("start"),"已执行")
            w.thread.join()
            self.assertEqual(agent.snapshot()['config'],c)
            self.assertNotEqual(send("start"),"已执行")
            self.assertEqual(send("pause"),"已执行")
            self.assertTrue(w.ctl.pause.is_set())
            agent.attention=True
            self.assertNotEqual(send("resume"),"已执行")
            agent.attention=False
            self.assertEqual(send("resume"),"已执行")
            self.assertEqual(send("stop"),"已执行")
            self.assertTrue(w.ctl.stop.is_set())
            w.tick()
            self.assertEqual(agent.state(),"idle")
            w.close()
