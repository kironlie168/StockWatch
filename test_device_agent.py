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

    def test_profiles(self):
        app = desk.QApplication.instance() or desk.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(desk,"DATA",Path(folder)):
            w = desk.Window(store.History(":memory:"))
            w.mode.setCurrentIndex(2)
            w.gear.setCurrentIndex(3)
            w.live_limit.setValue(50)
            w.mode.setCurrentIndex(3)
            self.assertTrue(w.gear.isEnabled())
            for i,rpm in enumerate([10,15,18,22]):
                w.gear.setCurrentIndex(i)
                self.assertEqual((w.live_slots.value(),w.live_rpm.value(),w.gear.currentIndex()),((1,2,2,3)[i],rpm,i))
            w.live_limit.setValue(12)
            w.gear.setCurrentIndex(2)
            w.mode.setCurrentIndex(2)
            self.assertEqual((w.gear.currentIndex(),w.live_limit.value()),(3,50))
            w.mode.setCurrentIndex(3)
            self.assertEqual((w.gear.currentIndex(),w.live_limit.value()),(2,12))
            profiles=w.agent.snapshot()["profiles"]
            self.assertEqual(profiles["attributes"],dict(slots=2,rpm=18,limit=12))
            self.assertEqual(profiles["inventory"],dict(slots=3,rpm=22,limit=50))
            dialog=desk.preferences.Preferences(w,w.cfg,lambda:False)
            dialog.attribute_gear.setCurrentIndex(1)
            self.assertEqual(dialog.fields["attr_speed"].value(),15)
            self.assertEqual(dialog.fields["speed"].value(),22)
            dialog.reject()
            w.close()

    def test_attributes(self):
        app = desk.QApplication.instance() or desk.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(desk,"DATA",Path(folder)), patch.object(
                desk.live,"execute",new=AsyncMock(return_value="已停止 · 0")):
            w = desk.Window(store.History(":memory:"))
            c = dict(shop="CD2",slots=3,rpm=22,limit=0,kind="attributes")
            with self.assertRaises(ValueError):
                validate_config(dict(c,slots=7))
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
