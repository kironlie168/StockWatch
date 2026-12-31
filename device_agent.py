"""Opt-in, outbound-only CD device control. All actions run on the Qt thread."""
import queue
import secrets
import socket
import threading
import time

import psutil
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

import live
import preferences
import store


def validate_config(c):
    if not isinstance(c, dict) or c.get("shop") not in ("CD1", "CD2"):
        raise ValueError("店铺无效")
    for k, low, high in (("slots", 1, 6), ("rpm", 1, 22), ("limit", 0, 10000)):
        if type(c.get(k)) is not int or not low <= c[k] <= high:
            raise ValueError("盘点参数无效")
    return c["shop"], c["slots"], c["rpm"], c["limit"]


class Agent:
    locked = attention = False

    def __init__(self, w, version):
        self.w, self.version = w, version
        self.marker = store.DATA / "device-center"
        self.session = secrets.token_hex(16)
        self.out = queue.Queue()
        self.pending = False
        self.next = 0
        self.ack = None
        self.failures = 0
        self.retry_after = 0
        self.host = ""
        try:
            self.host = self.marker.read_text("ascii").strip()
            w.remote.setChecked(bool(self.host) and self.host == store.server_host())
        except (ValueError, OSError):
            pass
        w.remote.setToolTip("允许已配对的 CD 服务器查看本机状态、配置和启停正式盘点")
        w.remote.clicked.connect(self.toggle)
        self.timer = QTimer(w)
        self.timer.timeout.connect(self.poll)
        self.timer.start(500)

    def toggle(self, enabled):
        self.session = secrets.token_hex(16)
        self.ack = None
        self.next = 0
        try:
            if enabled:
                host = store.server_host()
                if QMessageBox.question(self.w, "设备中心",
                        f"允许 {host} 的设备中心查看本机状态、配置和远程启停正式盘点？正式盘点会回传 CD 并可能触发库存和价格变化。",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    self.w.remote.setChecked(False)
                    return
                self.marker.write_text(host, "ascii")
                self.host = host
            else:
                self.marker.unlink(missing_ok=True)
                self.w.remote.setText("设备中心")
        except (ValueError, OSError) as e:
            self.w.remote.setChecked(False)
            QMessageBox.warning(self.w, "设备中心", str(e))

    def state(self):
        w = self.w
        if not w.active:
            if self.locked or time.monotonic() < self.retry_after:
                return "protected"
            return "busy" if w.update_blocked() else "idle"
        if not w.parameters.get("live"):
            return "busy"
        if w.ctl.stop.is_set():
            return "stopping"
        if self.attention:
            return "protected"
        if w.ctl.pause.is_set():
            return "paused"
        if w.cooldown:
            return "cooldown"
        return "standby" if w.standby and not w.slots else "running"

    def snapshot(self):
        w = self.w
        active = w.active and w.parameters.get("live")
        c = w.parameters if active else dict(shop=w.live_shop.currentText(), slots=w.live_slots.value(),
                                          rpm=w.live_rpm.value(), limit=w.live_limit.value())
        return dict(session=self.session, name=socket.gethostname(), version=self.version,
                    state=self.state(), job=w.j if active else 0, ack=self.ack,
                    config={k: c[k] for k in ("shop","slots","rpm","limit")},
                    cpu=round(psutil.cpu_percent()), memory=round(psutil.virtual_memory().percent),
                    done=w.session if active else 0, errors=w.errors if active else 0,
                    rate=round(len(w.recent_valid)*60/max(15,min(300,time.monotonic()-w.started)),1) if active else 0,
                    inflight=len(w.slots) if active else 0, detail=w.status.text()[:150] if active or self.locked else "")

    def apply(self, cmd):
        w = self.w
        state = self.state()
        op = cmd["action"]
        if (cmd.get("session") != self.session or cmd.get("job") != (w.j if w.active else 0)
                or w.closing or w.managing or QApplication.activeModalWidget()):
            return "状态已变化或存在弹窗"
        if op in ("start","configure") and state == "idle":
            shop, slots, rpm, limit = validate_config(cmd["config"])
            w.mode.setCurrentIndex(2)
            w.live_shop.setCurrentText(shop)
            w.live_slots.setValue(slots)
            w.live_rpm.setValue(rpm)
            w.live_limit.setValue(limit)
            cfg = dict(w.cfg, channels=slots, speed=rpm, limit=limit, shop=shop)
            preferences.save_settings(w.settings, cfg)
            w.cfg.update(cfg)
            if op == "start":
                w.reload(live.create(w.db, shop, dict(cfg, slots=slots, rpm=rpm), limit))
                w.start()
        elif op == "pause" and state in ("running","standby","cooldown"):
            w.pause()
        elif op == "resume" and state == "paused":
            w.pause()
        elif op == "stop" and state in ("running","standby","cooldown","paused"):
            if w.cooldown:
                self.retry_after = max(self.retry_after, w.cooldown[1])
            w.stop()
        else:
            return "当前状态不允许该操作"
        return "已执行"

    def poll(self):
        w = self.w
        if not self.out.empty():
            session, sent, result = self.out.get()
            self.pending = False
            if session == self.session:
                self.failures = 0 if result else min(4,self.failures+1)
                w.remote.setText("设备中心 · 在线" if result else "设备中心 · 重连中")
                self.next = time.monotonic() + (min(45,3*2**self.failures) if not result else 3)
                cmd = result.get("command") if result else None
                if (cmd and cmd.get("id") != (self.ack or {}).get("id")
                        and time.monotonic()-sent < min(6,cmd.get("ttl",0)/1000)):
                    self.ack = dict(id=cmd["id"], result="执行失败")
                    try:
                        if w.remote.isChecked() and store.server_host() == self.host:
                            self.ack["result"] = self.apply(cmd)
                    except Exception:
                        w.logbox.appendPlainText("设备中心指令执行失败")
                    self.next = 0
        if self.pending or not w.remote.isChecked() or time.monotonic() < self.next:
            return
        payload = self.snapshot()
        host = self.host
        def send():
            result = None
            sent = time.monotonic()
            try:
                client = live.Client("CD1")
                if client.server == f"https://{host}:8794":
                    result = client.call("heartbeat", payload)
            except Exception:
                pass
            self.out.put((payload["session"], sent, result))
        self.pending = True
        threading.Thread(target=send, daemon=True).start()
