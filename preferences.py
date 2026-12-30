"""StockWatch desktop preferences. Credentials stay in Windows DPAPI."""
import json
import os
import ssl
from ipaddress import IPv4Address
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)
import live
import store

RANGES = {
    "channels": (1, 6, 2), "limit": (0, 10000, 0), "speed": (1, live.MAX_RPM, 6),
    "slots": (1, 8, 4), "rpm": (1, 60, 12), "days": (1, 60, 5),
    "recycle": (5, 250, 40), "sample": (1, 10000, 50),
}
DEFAULTS = {k: spec[2] for k, spec in RANGES.items()}
DEFAULTS.update(shop="CD1", mode="手动测试", tray=True, light=False)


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
    if raw.get("mode") in ("手动测试", "运营池对照", "正式盘点"):
        cfg["mode"] = raw["mode"]
    elif connected():
        cfg["mode"] = "正式盘点"
    if raw.get("shop") in ("CD1", "CD2"):
        cfg["shop"] = raw["shop"]
    cfg["tray"] = raw.get("tray") is not False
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
    pem = Path(cert).read_bytes()
    if b"PRIVATE KEY" in pem or len(pem) > 1024 * 1024:
        raise ValueError("请选择服务器公开证书，不能包含私钥")
    ssl.create_default_context(cadata=pem.decode("ascii"))
    write_file(store.ROOT / "i7.crt", pem)
    write_file(store.ROOT / "server.txt", host.encode("ascii"))


class Preferences(QDialog):
    def __init__(self, parent, cfg, autostart, page=0):
        super().__init__(parent)
        self.autostart = autostart
        self.setWindowTitle("StockWatch · 设置")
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
        field("shop", "默认店铺", ["CD1", "CD2"])
        field("channels", "并发通道", unit=" 路")
        gear = QComboBox()
        gear.addItems([f"{name}   ·   每分钟 {n} 件" for name, n in live.PRESETS.items()] + ["自定义"])
        form.addRow("速度档位", gear)
        speed = field("speed", "全机上限", unit=" 件 / 分")
        field("limit", "单批件数", unit=" 件").setSpecialValueText("持续领取")
        note = QLabel()
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        rates = list(live.PRESETS.values())

        def update(n):
            gear.blockSignals(True)
            gear.setCurrentIndex(rates.index(n) if n in rates else len(rates))
            gear.blockSignals(False)
            note.setText(f"起步 {live.start_rate(n)} 件/分，间隔至少 {60/n:.1f} 秒。异常后连续正常 5 分钟再逐步提速。")
        speed.valueChanged.connect(update)
        gear.currentIndexChanged.connect(lambda i: speed.setValue(rates[i]) if 0 <= i < len(rates) else speed.setFocus())
        update(speed.value())

        form = section("本地测试", "手动测试与运营池对照均不回传。对照模式使用店铺的配送时效。")
        field("slots", "并发通道", unit=" 路")
        field("rpm", "每分钟打开页面", unit=" 页")
        field("days", "手动测试配送期限", unit=" 天")
        field("recycle", "每个页签处理数量", unit=" 件")
        field("sample", "运营池抽样数量", unit=" 件")

        form = section("CD 连接", "使用 HTTPS 连接 8794 端口。只导入管理员提供的可信证书。保存后在工作台检查配对。")
        self.host = QLineEdit()
        self.host.setPlaceholderText("服务器 IPv4 地址")
        try:
            self.host.setText(store.server_host())
        except ValueError:
            pass
        self.original = self.host.text()
        form.addRow("服务器", self.host)
        self.cert = store.ROOT / "i7.crt"
        self.cert_changed = False
        self.certname = QLabel("已配置 i7.crt" if self.cert.exists() else "未导入")
        pick = QPushButton("选择证书")
        def select():
            file, _ = QFileDialog.getOpenFileName(self, "选择可信证书", "", "PEM 证书 (*.crt *.pem *.cer)")
            if file:
                self.cert = Path(file)
                self.cert_changed = True
                self.certname.setText(self.cert.name[:32])
        pick.clicked.connect(select)
        row = QHBoxLayout()
        row.addWidget(self.certname)
        row.addWidget(pick)
        form.addRow("服务器证书", row)
        form.addRow("设备名称", QLabel(live.NAME))
        form.addRow(QLabel("手动测试可以跳过此项。更换服务器后须重新检查配对。"))

        form = section("通用", "启动工作台不会自动领取任务。历史批次续盘沿用原来的运行参数。")
        field("mode", "启动模式", ["手动测试", "运营池对照", "正式盘点"])
        self.tray = QCheckBox("最小化时收进系统托盘")
        self.tray.setChecked(cfg["tray"])
        form.addRow(self.tray)
        self.startup = QCheckBox("登录 Windows 后启动到托盘")
        self.startup.setChecked(autostart())
        form.addRow(self.startup)
        folder = QPushButton("打开本机数据目录")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(store.ROOT))))
        form.addRow(folder)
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
        reset.clicked.connect(defaults)
        reset.setToolTip("保留服务器、证书及开机启动设置")
        actions.addWidget(reset)
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        save = QPushButton("保存设置")
        save.setObjectName("go")
        save.clicked.connect(self.commit)
        actions.addWidget(save)
        self.tabs.setCurrentIndex(page)

    def commit(self):
        self.result_cfg = dict(light=False, tray=self.tray.isChecked())
        for key, w in self.fields.items():
            self.result_cfg[key] = w.value() if isinstance(w, QSpinBox) else w.currentText()
        try:
            if self.cert_changed or self.host.text() != self.original:
                self.tabs.setCurrentIndex(2)
                if not self.cert.exists():
                    raise ValueError("请先选择服务器证书")
                configure(self.host.text(), self.cert)
            if self.startup.isChecked() != self.autostart():
                self.autostart(self.startup.isChecked())
            save_settings(self.parent().settings, self.result_cfg)
        except (OSError, ValueError) as exc:
            self.error.setText("无法保存，请检查地址、证书和目录权限。 " + str(exc)[:100])
            return
        self.accept()
