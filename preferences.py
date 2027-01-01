"""AtlasRelay desktop preferences. Credentials stay in Windows DPAPI."""
import json
import queue
import threading
import pairing
import os
import ssl
from ipaddress import IPv4Address
from pathlib import Path

from PySide6.QtCore import QUrl, QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QInputDialog, QMessageBox, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)
import live
import store

RANGES = {
    "attr_slots": (1, 6, 1), "attr_speed": (1, live.MAX_RPM, 10), "attr_limit": (0, 10000, 0),
    "channels": (1, 6, 1), "limit": (0, 10000, 0), "speed": (1, live.MAX_RPM, 10),
    "slots": (1, 8, 4), "rpm": (1, 60, 12), "days": (1, 60, 5),
    "recycle": (5, 250, 40), "sample": (1, 10000, 50),
}
DEFAULTS = {k: spec[2] for k, spec in RANGES.items()}
DEFAULTS.update(shop="CD1", mode="手动测试", tray=True, light=False, auto_update=True)


def read_settings(path):
    cfg = DEFAULTS.copy()
    try:
        raw = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError
    except FileNotFoundError:
        raw = {}
    except (ValueError, OSError):
        return cfg, "设置文件无法读取，已使用默认值。请检查并重新保存。"
    if "speed" not in raw:
        try:
            raw["speed"] = int((path.parent / "live-rate.txt").read_text("ascii"))
        except (ValueError, OSError):
            pass
    for k, (lo, hi, _) in RANGES.items():
        if type(raw.get(k)) is int and lo <= raw[k] <= hi:
            cfg[k] = raw[k]
    if "attr_slots" not in raw and cfg["attr_speed"] in live.PRESETS.values():
        cfg["attr_slots"] = live.preset_slots(list(live.PRESETS.values()).index(cfg["attr_speed"]))
    if raw.get("mode") in ("手动测试", "运营池对照", "正式盘点", "补亚马逊属性"):
        cfg["mode"] = raw["mode"]
    elif connected():
        cfg["mode"] = "正式盘点"
    if raw.get("shop") in ("CD1", "CD2", "WT3"):
        cfg["shop"] = raw["shop"]
    cfg["tray"] = raw.get("tray") is not False
    cfg["auto_update"] = raw.get("auto_update") is not False
    return cfg, ""


def connected():
    try:
        store.server_host()
        store.server_context()
        return True
    except (OSError, ValueError):
        return False


def write_file(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def save_settings(path, cfg):
    write_file(path, store.dump(cfg).encode("utf8"))


def configure(host, cert):
    host = str(IPv4Address(host.strip()))
    pem = cert if isinstance(cert, bytes) else Path(cert).read_bytes()
    if b"PRIVATE KEY" in pem or len(pem) > 1024 * 1024:
        raise ValueError("请选择服务器公开证书，不能包含私钥")
    store.cert_context(pem)
    if pem.count(b"BEGIN CERTIFICATE") != 1:
        raise ValueError("仅支持单张服务器公开证书")
    write_file(store.ROOT / "i7.crt", pem)
    write_file(store.ROOT / "server.txt", host.encode("ascii"))
    return pairing.reuse(host, pem)


def discover(parent, address, finish, site=None):
    """All socket operations run off the GUI thread. Only the GUI can approve a new pin."""
    results = queue.Queue()
    timer = QTimer(parent)
    timer.setInterval(120)

    def run(fn, *args):
        try:
            results.put(fn(*args))
        except Exception as exc:
            results.put(exc)

    def submit(fn, *args):
        threading.Thread(target=run, args=(fn, *args), daemon=True).start()
        timer.start()

    def read(host):
        pem = pairing.fetch(host, site)
        return host, pem, pairing.match(host, pem) or site is not None

    def check():
        try:
            result = results.get_nowait()
        except queue.Empty:
            return
        timer.stop()
        if isinstance(result, list):
            host = result[0]
            if len(result) > 1:
                host, ok = QInputDialog.getItem(parent, "发现多台服务器", "选择星桥设备中心", result, 0, False)
                if not ok:
                    finish(None, "已取消选择")
                    timer.deleteLater()
                    return
            submit(read, host)
            return
        timer.deleteLater()
        if isinstance(result, Exception):
            finish(None, "连接未完成 · " + str(result)[:150])
            return
        host, pem, known = result
        if not known:
            msg = QMessageBox(parent)
            msg.setWindowTitle("首次连接 · 核对服务器指纹")
            msg.setText(f"星桥设备中心   {host}:8795\n\nSHA256\n{pairing.formatted(pem)}")
            msg.setInformativeText("请与管理员提供的指纹逐组核对。完全一致才可继续。取消不会发送配对凭据。")
            accept = msg.addButton("指纹一致，信任此服务器", QMessageBox.AcceptRole)
            cancel = msg.addButton("取消", QMessageBox.RejectRole)
            msg.setDefaultButton(cancel)
            msg.exec()
            if msg.clickedButton() != accept:
                finish(None, "未信任此服务器，原配置保持不变")
                return
        finish((host, pem), "证书已核验" if known else "已确认指纹")

    timer.timeout.connect(check)
    submit(pairing.candidates, address)
    return timer



class Preferences(QDialog):
    def __init__(self, parent, cfg, autostart, page=0):
        super().__init__(parent)
        self.autostart = autostart
        self.setWindowTitle("AtlasRelay · 设置")
        self.setMinimumWidth(580)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.fields = {}

        def section(title, note):
            widget = QWidget()
            widget.setObjectName("sheet")
            self.tabs.addTab(widget, title)
            form = QFormLayout(widget)
            form.setContentsMargins(20, 18, 20, 20)
            form.setSpacing(14)
            intro = QLabel(note)
            intro.setWordWrap(True)
            intro.setObjectName("hint")
            form.addRow(intro)
            return form

        def field(key, title, choices=None, unit=""):
            if choices:
                box = QComboBox()
                box.addItems(choices)
                box.setCurrentText(cfg[key])
            else:
                box = QSpinBox()
                box.setRange(*RANGES[key][:2])
                box.setValue(cfg[key])
                box.setSuffix(unit)
            self.fields[key] = box
            form.addRow(title, box)
            return box

        form = section("正式盘点", "各通道共用每分钟上限。设置在下次启动任务时生效。")
        field("shop", "默认店铺", ["CD1", "CD2", "WT3"])
        channels = field("channels", "并发通道", unit=" 路")
        def task_gear(attributes, slots):
            gear = QComboBox()
            gear.addItems([f"{name}   ·   每分钟 {n} 件" for name, n in live.PRESETS.items()] + ["自定义"])
            form.addRow("速度档位", gear)
            speed = field("attr_speed" if attributes else "speed", "全机上限", unit=" 件 / 分")
            field("attr_limit" if attributes else "limit", "单批件数", unit=" 件").setSpecialValueText("持续领取")
            note = QLabel()
            note.setWordWrap(True)
            note.setObjectName("muted")
            form.addRow(note)
            rates = list(live.PRESETS.values())

            def update():
                n = speed.value()
                gear.blockSignals(True)
                gear.setCurrentIndex(live.gear_index(n, slots.value(), attributes))
                gear.blockSignals(False)
                note.setText(f"起步 {live.start_rate(n)} 件/分，间隔至少 {60/n:.1f} 秒。异常后连续正常 5 分钟再逐步提速。")

            def choose(i):
                if 0 <= i < len(rates):
                    slots.setValue(live.preset_slots(i))
                    speed.setValue(rates[i])
                    update()
                else:
                    speed.setFocus()
                    speed.selectAll()
            speed.valueChanged.connect(update)
            slots.valueChanged.connect(update)
            gear.currentIndexChanged.connect(choose)
            update()
            return gear

        self.inventory_gear = task_gear(False, channels)

        form = section("本地测试", "手动测试与运营池对照均不回传。对照模式使用店铺的配送时效。")
        field("slots", "并发通道", unit=" 路")
        field("rpm", "每分钟打开页面", unit=" 页")
        field("days", "手动测试配送期限", unit=" 天")
        field("recycle", "每个页签处理数量", unit=" 件")
        field("sample", "运营池抽样数量", unit=" 件")

        form = section("设备连接", "局域网优先，已配对电脑自动同步备用通道。异地新电脑可导入管理员提供的连接配置。")
        self.host = QLineEdit()
        self.host.setPlaceholderText("服务器 IPv4 地址")
        try:
            self.host.setText(store.server_host())
        except ValueError:
            pass
        self.original = self.host.text()
        row = QHBoxLayout()
        row.addWidget(self.host)
        self.pending_site = None
        self.site_button = QPushButton("导入连接配置")
        self.site_button.clicked.connect(self.import_site)
        self.search = QPushButton("自动发现")
        self.fetch = QPushButton("获取证书")
        self.search.clicked.connect(lambda: self.find(None))
        self.fetch.clicked.connect(lambda: self.find(self.host.text()))
        row.addWidget(self.search)
        row.addWidget(self.fetch)
        row.addWidget(self.site_button)
        form.addRow("服务器", row)
        self.cert = store.ROOT / "i7.crt"
        self.cert_changed = False
        self.certname = QLabel("已配置 i7.crt" if self.cert.exists() else "未导入")
        self.pin = QLabel()
        self.pin.setObjectName("muted")
        self.pending = None
        self.searching = False
        self.imported = False
        if self.cert.exists():
            try:
                self.pin.setText(pairing.formatted(self.cert.read_bytes()))
            except (OSError, ValueError):
                self.pin.setText("证书不可读取，请重新选择")
        pick = self.pick = QPushButton("手动导入")
        def select():
            file, _ = QFileDialog.getOpenFileName(self, "选择可信证书", "", "PEM 证书 (*.crt *.pem *.cer)")
            if file:
                try:
                    pin = pairing.formatted(Path(file).read_bytes())
                except (OSError, ValueError):
                    self.error.setText("请使用 PEM 格式的服务器公开证书")
                    return
                self.pending = self.pending_site = None
                self.pin.setText(pin)
                self.cert = Path(file)
                self.cert_changed = True
                self.certname.setText(self.cert.name[:32])
        pick.clicked.connect(select)
        row = QHBoxLayout()
        row.addWidget(self.certname)
        row.addWidget(pick)
        form.addRow("服务器证书", row)
        form.addRow("SHA256", self.pin)
        form.addRow("设备名称", QLabel(live.NAME))
        form.addRow(QLabel("手动测试可以跳过此项。更换服务器后须重新检查配对。"))

        form = section("通用", "启动工作台不会自动领取任务。历史批次续盘沿用原来的运行参数。")
        field("mode", "启动模式", ["手动测试", "运营池对照", "正式盘点", "补亚马逊属性"])
        self.tray = QCheckBox("最小化时收进系统托盘")
        self.tray.setChecked(cfg["tray"])
        form.addRow(self.tray)
        self.startup = QCheckBox("登录 Windows 后启动到托盘")
        self.startup.setChecked(autostart())
        form.addRow(self.startup)
        self.update_box = QCheckBox("从 GitHub 自动更新正式版（空闲时重启）")
        self.update_box.setChecked(cfg.get("auto_update", True))
        form.addRow(self.update_box)
        folder = QPushButton("打开本机数据目录")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(store.ROOT))))
        form.addRow(folder)
        form = section("补亚马逊属性", "与盘点共用档位模板，独立保存速度和件数。所有通道共享速度上限。")
        self.attribute_gear = task_gear(True, field("attr_slots", "并发通道", unit=" 路"))
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setObjectName("warn")
        layout.addWidget(self.error)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        reset = QPushButton("恢复参数默认值")
        def defaults():
            for key, w in self.fields.items():
                if isinstance(w, QSpinBox):
                    w.setValue(DEFAULTS[key])
                else:
                    w.setCurrentText(DEFAULTS[key])
            self.tray.setChecked(True)
            self.update_box.setChecked(True)
        reset.clicked.connect(defaults)
        reset.setToolTip("保留服务器、证书及开机启动设置")
        actions.addWidget(reset)
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        save = self.save = QPushButton("保存设置")
        save.setObjectName("go")
        save.clicked.connect(self.commit)
        actions.addWidget(save)
        self.tabs.setCurrentIndex(page)

    def import_site(self):
        file, _ = QFileDialog.getOpenFileName(self, "导入管理员提供的配置", "", "星桥配置 (*.json)")
        if not file:
            return
        try:
            site = pairing.routes.read_profile(Path(file))
            if connected():
                pairing.routes.confirm(site)
        except (ValueError, OSError) as exc:
            self.error.setText("配置无效 · " + str(exc)[:100])
            return
        if QMessageBox.question(self, "确认设备中心",
                f"仅导入管理员提供的配置。请核对服务器 {site['lan']} 和证书指纹\n{site['pin'][:32]}\n{site['pin'][32:]}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.find(site["lan"], site)

    def find(self, host, site=None):
        if self.searching:
            return
        self.searching = True
        self.pending = self.pending_site = None
        self.cert_changed = False
        self.pin.clear()
        self.certname.setText("等待核验")
        for widget in (self.host, self.pick, self.save, self.search, self.fetch, self.site_button):
            widget.setEnabled(False)
        self.error.setText("正在查找设备中心并校验证书，请稍候…")

        def finish(result, message):
            if not self.isVisible():
                return
            self.searching = False
            for widget in (self.host, self.pick, self.save, self.search, self.fetch, self.site_button):
                widget.setEnabled(True)
            self.error.setText(message)
            self.certname.setText("未更改")
            if result:
                self.pending_site = site
                self.pending = result
                address, pem = result
                self.host.setText(address)
                self.pin.setText(pairing.formatted(pem))
                self.certname.setText("已获取 · 保存后生效")
                self.cert_changed = True
        self.discovery = discover(self, host, finish, site)

    def reject(self):
        if self.searching:
            self.discovery.stop()
        super().reject()

    def commit(self):
        if self.searching:
            return
        self.result_cfg = dict(light=False, tray=self.tray.isChecked(),
                               auto_update=self.update_box.isChecked())
        for key, w in self.fields.items():
            self.result_cfg[key] = w.value() if isinstance(w, QSpinBox) else w.currentText()
        try:
            if self.cert_changed or self.host.text() != self.original:
                self.tabs.setCurrentIndex(2)
                if self.pending:
                    address, cert = self.pending
                    if address != self.host.text().strip():
                        raise ValueError("地址已变化，请重新获取证书")
                else:
                    if not self.cert_changed or not self.cert.exists():
                        self.find(self.host.text())
                        return
                    cert = self.cert
                self.imported = configure(self.host.text(), cert)
                if self.pending_site:
                    pairing.routes.save(self.pending_site)
            if self.startup.isChecked() != self.autostart():
                self.autostart(self.startup.isChecked())
            save_settings(self.parent().settings, self.result_cfg)
        except (OSError, ValueError) as exc:
            self.error.setText("无法保存，请检查地址、证书和目录权限。 " + str(exc)[:100])
            return
        self.accept()
