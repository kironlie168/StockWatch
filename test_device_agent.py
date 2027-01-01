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

    def test_update_and_restart(self):
        import sys, time
        app = desk.QApplication.instance() or desk.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(desk,"DATA",Path(folder)), patch.object(
                desk.live,"execute",new=AsyncMock(return_value="已停止 · 0")):
            w = desk.Window(store.History(":memory:"))
            a = w.agent
            a.host = "example"
            w.remote.setChecked(True)
            cfg = dict(shop="CD2",slots=2,rpm=15,limit=7,kind="attributes")
            def send(op):
                return a.apply(dict(session=a.session,job=w.j if w.active else 0,action=op,config=cfg))
            self.assertEqual(send("start"), "已执行")
            w.thread.join()
            with patch.object(sys,"frozen",True,create=True), patch.object(w,"check_update"), patch.object(
                    w,"apply_update") as install, patch.object(store,"server_host",return_value=a.host):
                send("update")
                w.update_result(None)
                self.assertFalse(w.ctl.stop.is_set())
                send("update")
                w.update_result(ValueError())
                self.assertFalse(w.ctl.stop.is_set())
                send("update")
                w.update_result("4.2.1")
                w.update_tick()
                self.assertTrue(w.ctl.stop.is_set())
                install.assert_not_called()
                w.ctl.claimed = 2
                w.tick()
                w.update_tick()
                install.assert_called_once_with(dict(version="4.2.1",host=a.host,config=dict(cfg,limit=5)))
                w.pending_version = None
                a.locked = True
                self.assertNotEqual(send("restart"), "已执行")
                w.ctl.queue_restart_at = time.monotonic()+150
                a.ended("业务连接保护 · 等待服务恢复")
                self.assertIsNotNone(a.restart_config)
                self.assertFalse(a.can_restart())
                a.retry_after = 0
                self.assertTrue(a.can_restart())
                a.restart_config = None
                w.ctl.service_until = time.monotonic()+60
                a.ended("保护暂停 · ASIN · 连续两次 HTTP 503，已停止访问")
                self.assertNotEqual(send("restart"), "已执行")
                a.retry_after = 0
                self.assertTrue(a.snapshot()["canRestart"])
                cfg["shop"] = "CD1"
                self.assertEqual(send("restart"), "已执行")
                w.thread.join()
                self.assertEqual(a.snapshot()["config"],dict(cfg,shop="CD2",limit=5))
                w.tick()
            w.close()

    def test_remote_update_before_first_task(self):
        import sys
        app = desk.QApplication.instance() or desk.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(desk, "DATA", Path(folder)):
            w = desk.Window(store.History(":memory:"))
            a = w.agent
            a.host = "example"
            w.remote.setChecked(True)
            with patch.object(sys, "frozen", True, create=True), patch.object(w, "check_update"), patch.object(
                    w, "apply_update") as install, patch.object(store, "server_host", return_value=a.host):
                for result in (None, ValueError(), "4.2.2"):
                    self.assertTrue(a.snapshot()["canUpdate"])
                    self.assertEqual(a.apply(dict(action="update", job=0, session=a.session)), "已接收更新请求")
                    w.update_tick()
                    install.assert_not_called()
                    w.update_result(result)
                    w.update_tick()
                    w.update_tick()
                    self.assertFalse(w.active)
                    self.assertFalse(a.phase)
                install.assert_called_once_with(None)
            w.close()

    def test_independent_heartbeat(self):
        import urllib.request, io
        with tempfile.TemporaryDirectory() as folder, patch.object(store,"DATA",Path(folder)), patch.object(
                store,"server_host",return_value="192.0.2.1"), patch.object(store,"server_context"), patch.object(
                desk.live,"protect",side_effect=lambda v,*args:v), patch.object(urllib.request,"build_opener") as opener:
            client = desk.live.Client("CD1")
            for op, port in [("pair",8795),("heartbeat",8795),("claim",8794),("report",8794)]:
                opener.return_value.open.return_value=io.BytesIO(b'{"ok":true}')
                client.call(op,{})
                req=opener.return_value.open.call_args.args[0]
                self.assertEqual(req.host, f"192.0.2.1:{port}")
                self.assertEqual(req.selector.split("?")[0],"/api/robot/"+op)

    @patch.object(store, "server_host", return_value="192.168.1.5")
    def test_probe_without_task(self, host):
        import time
        app = desk.QApplication.instance() or desk.QApplication([])
        with tempfile.TemporaryDirectory() as folder, patch.object(desk, "DATA", Path(folder)), patch.object(
                desk.preferences, "connected", return_value=True), patch.object(desk.live, "Client") as client, patch.object(
                desk.live.enrichment, "Queue") as attributes:
            w = desk.Window(store.History(":memory:"))
            client.return_value.device = "1234567890"
            client.return_value.check_pairing.return_value = "12345678"
            def check(mode, expected):
                w.mode.setCurrentIndex(mode)
                w.probe()
                deadline = time.monotonic() + 3
                while w.busy and time.monotonic() < deadline:
                    time.sleep(.01)
                    w.tick()
                self.assertFalse(w.busy)
                self.assertTrue(w.startbtn.isEnabled())
                self.assertIn(expected, w.status.text())
                self.assertFalse(w.active)
            check(2, "12345678")
            self.assertIsNone(w.j)
            j = desk.live.create(w.db, "CD1", dict(w.cfg, slots=2, rpm=15))
            w.reload(j)
            check(3, "星桥设备中心已配对")
            attributes.assert_not_called()
            client.return_value.probe.assert_not_called()
            self.assertFalse(w.agent.locked)
            client.return_value.check_pairing.side_effect = desk.live.Pairing("配对码 12345678")
            check(2, "配对码 12345678")
            self.assertFalse(w.agent.locked)
            client.return_value.check_pairing.side_effect = desk.live.PendingPair("等待审批")
            check(2, "等待审批")
            self.assertTrue(w.pair_timer.isActive())
            client.return_value.check_pairing.side_effect = None
            w.poll_pair()
            deadline = time.monotonic() + 3
            while w.busy and time.monotonic() < deadline:
                time.sleep(.01)
                w.tick()
            self.assertFalse(w.pair_timer.isActive())
            self.assertIn("星桥设备中心已配对", w.status.text())
            w.agent.locked = True
            w.stream.put(("utility_end", "环境检查结束"))
            w.tick()
            self.assertTrue(w.agent.locked)
            self.assertEqual(w.j, j)
            client.return_value.call.assert_not_called()
            w.close()
