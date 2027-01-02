"""Opt-in, outbound-only CD device control. All actions run on the Qt thread."""
import queue
import json
import sys
import os
import secrets
import socket
import threading
import time

import psutil
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

import live
import guardian
import preferences
import store


def validate_config(c):
    if not isinstance(c, dict) or c.get("shop") not in ("CD1", "CD2", "WT3"):
        raise ValueError("店铺无效")
    for k, low, high in (("slots", 1, 6), ("rpm", 1, 22), ("limit", 0, 10000)):
        if type(c.get(k)) is not int or not low <= c[k] <= high:
            raise ValueError("盘点参数无效")
    if c.get("kind", "inventory") not in ("inventory","attributes"):
        raise ValueError("任务类型或通道无效")
    return c["shop"], c["slots"], c["rpm"], c["limit"]


class Agent:
    locked = attention = False
    phase = notice = latest = ""
    restart_config = resume_config = None
    update_job = 0

    def remaining(self):
        c = dict(self.task_config)
        if c["limit"]:
            c["limit"] -= getattr(self.w.ctl, "claimed", 0)
            if c["limit"] <= 0:
                return None
        return c

    def ended(self, message):
        w = self.w
        until = getattr(w.ctl, "service_until", 0)
        queue_until = getattr(w.ctl, "queue_restart_at", 0)
        if (queue_until and w.parameters.get("live") and not self.attention
                and message.startswith(("业务连接保护 · ", "读取保护 · ")) and not getattr(w.ctl, "unsafe_restart", False)):
            self.restart_config = self.remaining()
            self.retry_after = max(self.retry_after, queue_until, until)
        if (w.parameters.get("live") and until and not self.attention
                and message.startswith("保护暂停 · ") and "连续两次 HTTP 503" in message
                and not getattr(w.ctl, "unsafe_restart", False)):
            self.restart_config = self.remaining()
            self.retry_after = max(self.retry_after, until)
        if self.phase:
            if (self.phase == "drain" and message.startswith("已停止 · ")
                    and not self.attention and not self.locked and not w.cooldown
                    and not getattr(w.ctl, "unsafe_restart", False)):
                self.resume_config = self.remaining()
                self.phase = "install"
                self.notice = "回传结束，准备安装"
            else:
                self.cancel_update("任务状态变化，取消远程更新")

    def cancel_update(self, message):
        self.phase = ""
        self.resume_config = None
        self.notice = message

    def eligible(self):
        w = self.w
        return (bool(getattr(sys, "frozen", False)) and not self.phase
                and self.state() in ("idle", "running", "standby")
                and not w.text.toPlainText().strip())

    def can_restart(self):
        return bool(self.locked and not self.w.active and self.restart_config
                    and time.monotonic() >= self.retry_after and not self.w.update_blocked())

    def checked(self, result):
        if isinstance(result, Exception):
            self.cancel_update("更新检查失败，请重试")
            return
        self.latest = result or self.version
        if self.phase == "check":
            if not result:
                self.cancel_update("已是最新版本")
                return
            self.phase = "ready"
            self.notice = "新版已验签，等待安装"

    def maintenance(self):
        w = self.w
        if not self.phase:
            return False
        if not w.remote.isChecked() or w.closing or self.locked or self.attention or w.cooldown:
            self.cancel_update("设备状态变化，取消远程更新")
        elif self.phase == "ready":
            if self.update_job != (w.j if w.active else 0) or self.state() not in ("idle","running","standby"):
                self.cancel_update("任务变化，取消远程更新")
            elif w.active:
                self.phase = "drain"
                self.notice = "等待在途商品回传"
                w.stop()
            else:
                self.phase = "install"
        elif self.phase == "install":
            try:
                trusted = store.server_host() == self.host
            except (ValueError, OSError):
                trusted = False
            if w.update_blocked() or not trusted:
                self.cancel_update("本机状态变化，取消安装")
            else:
                resume = dict(version=w.pending_version, host=self.host, config=self.resume_config) if self.resume_config else None
                self.cancel_update("正在安装")
                w.apply_update(resume)
        return True


    def __init__(self, w, version):
        self.w, self.version = w, version
        name = os.environ.pop(guardian.CHANNEL, None)
        self.buf = guardian.memory(name) if name else None
        w.autorun.setVisible(bool(name))
        if name:
            w.autorun.setToolTip("当前 Windows 用户登录后启动守护进程，在托盘待命")
            try:
                w.autorun.setChecked(guardian.startup())
                w.autorun.clicked.connect(self.startup)
            except OSError:
                w.autorun.setEnabled(False)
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
        w.remote.setToolTip("允许已配对的星桥设备中心查看本机状态、配置和启停正式盘点及补属性")
        w.remote.clicked.connect(self.toggle)
        self.timer = QTimer(w)
        self.timer.timeout.connect(self.exchange if name else self.poll)
        self.timer.start(500)
        if name:
            initial = guardian.read(self.buf, guardian.DOWN) or {}
            resume = initial.get("resume")
            if resume:
                self.locked = True
                QTimer.singleShot(0, lambda: self.recover(resume))

        handoff = os.environ.pop("ATLAS_RESUME", "")
        if handoff and name and not initial.get("resume"):
            resume = json.loads(handoff)
            if resume.get("version") == version:
                self.locked = True
                QTimer.singleShot(0, lambda: self.recover(resume))

    def startup(self, enabled):
        try:
            guardian.startup(enabled)
        except (ValueError,OSError) as e:
            self.w.autorun.setChecked(not enabled)
            QMessageBox.warning(self.w, "登录自启", str(e))

    def recover(self, resume):
        if resume.get("config") and self.w.remote.isChecked() and self.host == resume.get("host"):
            try:
                if store.server_host() == self.host:
                    self.locked = False
                    result = self.apply(dict(session=self.session,action="start",config=resume["config"],job=0))
                    if result=="已执行":
                        guardian.log("已重新启动持续盘点，重新核验业务连接和配送地区")
                        return
            except Exception:
                pass
        self.locked = True
        self.w.status.setText("工作台已恢复，之前任务需要本机检查，请确认后手动启动")

    def exchange(self):
        w = self.w
        now = time.monotonic()
        data = guardian.read(self.buf, guardian.DOWN) or {}
        valid = 0 <= now-data.get("at",-100) < 5
        enabled = w.remote.isChecked()
        if enabled:
            status = data.get("network","连接中") if valid else "守护失联"
            w.remote.setText("设备中心 · "+status)
        request = data.get("request") if valid and enabled else None
        if request and request["until"]>now:
            cmd = request["cmd"]
            if cmd["session"]==self.session and cmd["id"]!=(self.ack or {}).get("id"):
                self.ack = dict(id=cmd["id"],result="执行失败")
                try:
                    if store.server_host()==self.host:
                        self.ack["result"]=self.apply(cmd)
                except Exception:
                    w.logbox.appendPlainText("设备中心指令执行失败")
        guardian.write(self.buf, guardian.UP, dict(at=now,host=self.host if enabled else "",
                                                   payload=self.snapshot()))

    def toggle(self, enabled):
        self.session = secrets.token_hex(16)
        self.ack = None
        self.next = 0
        try:
            if enabled:
                host = store.server_host()
                if QMessageBox.question(self.w, "设备中心",
                        f"允许 {host}:8795 的设备中心查看本机状态、配置、安装已签名的正式更新和远程启停正式盘点及补亚马逊属性？补属性可能触发新品淘汰、清零或下架。正式盘点会回传所选平台 并可能触发库存和价格变化。",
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
        config = {k:c[k] for k in ("shop","slots","rpm","limit")}
        if c.get("attributes") if active else w.mode.currentIndex() == 3:
            config["kind"] = "attributes"
        profiles = dict(
            inventory=dict(slots=w.cfg["channels"], rpm=w.cfg["speed"], limit=w.cfg["limit"]),
            attributes=dict(slots=w.cfg["attr_slots"], rpm=w.cfg["attr_speed"], limit=w.cfg["attr_limit"]))
        presets = [dict(name=name, rpm=rpm, slots=live.preset_slots(i))
                   for i, (name, rpm) in enumerate(live.PRESETS.items())]
        detail = w.status.text()[:120] if active or self.locked else ""
        if self.restart_config and self.locked:
            left = int(max(0,self.retry_after-time.monotonic())+0.99)
            detail += f" · 冷却 {left} 秒" if left else " · 可重新检查"
        return dict(updateCapable=bool(getattr(sys,"frozen",False)), canUpdate=self.eligible(),
                    canRestart=self.can_restart(), updating=bool(self.phase), latest=self.latest,
                    updateNote=self.notice, profiles=profiles, presets=presets, wortenCapable=True, parallelAttributes=True, attributesCapable=True, session=self.session, name=socket.gethostname(), version=self.version,
                    state=self.state(), job=w.j if active else 0, ack=self.ack,
                    config=config,
                    cpu=round(psutil.cpu_percent()), memory=round(psutil.virtual_memory().percent),
                    done=w.session if active else 0, errors=w.errors if active else 0,
                    outcomes=dict(w.outcomes) if active and hasattr(w,"outcomes") else dict(business=0,read=0,report=0),
                    rate=round(len(w.recent_valid)*60/max(15,min(300,time.monotonic()-w.started)),1) if active else 0,
                    inflight=len(w.slots) if active else 0, detail=detail)

    def apply(self, cmd):
        w = self.w
        state = self.state()
        op = cmd["action"]
        if (cmd.get("session") != self.session or cmd.get("job") != (w.j if w.active else 0)
                or w.closing or w.managing or QApplication.activeModalWidget()):
            return "状态已变化或存在弹窗"
        if self.phase:
            return "更新中"
        if op == "update" and self.eligible():
            self.update_job = cmd["job"]
            self.phase = "check"
            self.notice = "检查并下载签名更新"
            w.pending_version = None
            w.check_update(True)
            return "已接收更新请求"
        if op == "restart" and self.can_restart():
            op, state = "start", "idle"
            cmd = dict(cmd, config=self.restart_config)
        if op in ("start","configure") and state == "idle":
            shop, slots, rpm, limit = validate_config(cmd["config"])
            attributes = cmd["config"].get("kind") == "attributes"
            w.mode.setCurrentIndex(3 if attributes else 2)
            w.live_shop.setCurrentText(shop)
            w.live_slots.setValue(slots)
            w.live_rpm.setValue(rpm)
            w.live_limit.setValue(limit)
            cfg = dict(w.cfg, shop=shop, mode=w.mode.currentText())
            if attributes:
                cfg.update(attr_slots=slots, attr_speed=rpm, attr_limit=limit)
            else:
                cfg.update(channels=slots, speed=rpm, limit=limit)
            preferences.save_settings(w.settings, cfg)
            w.cfg.update(cfg)
            if op == "start":
                w.reload(live.create(w.db, shop, dict(cfg, attributes=attributes, slots=slots, rpm=rpm), limit))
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
                w.remote.setText("设备中心 · " + (live.routes.channel() if result else "重连中"))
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
                if client.center == f"https://{host}:8795":
                    result = client.call("heartbeat", payload)
            except Exception:
                pass
            self.out.put((payload["session"], sent, result))
        self.pending = True
        threading.Thread(target=send, daemon=True).start()
