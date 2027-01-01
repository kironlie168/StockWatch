import sys, os, time, asyncio, threading, queue, json, traceback
from pathlib import Path
from collections import deque
from math import ceil

# Start directly with the base interpreter on Windows. The uv redirector
# causes sandboxed Chrome to exit before its first tab on this PC.
if not getattr(sys, "frozen", False) and sys.platform == "win32" and sys.prefix == sys.base_prefix:
    import site
    site.addsitedir(str(Path(__file__).resolve().parent / ".venv/Lib/site-packages"))
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QFrame,
    QSpinBox,
    QComboBox,
    QPlainTextEdit,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QAbstractItemView,
    QFileDialog,
    QMessageBox,
    QLineEdit,
    QProgressBar,
    QCheckBox,
    QSystemTrayIcon,
    QMenu,
    QDialog,
    QDialogButtonBox,
    QStackedWidget,
)
from PySide6.QtCore import Qt, QTimer, QLockFile, QEvent, QUrl
from PySide6.QtGui import QIcon, QPixmap, QPainter, QPen, QColor, QDesktopServices
import psutil
import preferences
import store, runner, lab
from store import DATA, OUT, ROOT, now

import updater
VERSION = "4.5.1"
UPDATES = ROOT / "updates"
STYLE = """
QWidget {font: 10pt "Microsoft YaHei UI";color:#162e48;background:#f1f5f9;}
QFrame#panel, QWidget#sheet {background:white;border:1px solid #dae4ed;border-radius:10px}
QFrame#panel QLabel, QWidget#plain,QWidget#sheet QLabel,QCheckBox{background:transparent;border:0}
QFrame#nav {background:#122b46;border-radius:11px}
QFrame#nav QLabel {background:transparent;color:#c0d3e6}
QFrame#nav QLabel#brand {color:white;font-size:20px}
QFrame#nav QPushButton {color:#f2f8ff;background:#203f60;border:1px solid #385370;padding:7px 13px}
QFrame#nav QSpinBox,QComboBox{background:white;min-height:28px}


QStackedWidget{background:white}
QPushButton:hover{background:#305374}
QFrame#nav QPushButton:disabled{color:#8799ae}
QFrame#nav QLabel#badge {color:#8df4d6;background:#124d53;padding:5px 10px;border-radius:6px}
QLabel#hint, QWidget#sheet QLabel#hint {color:#245689;background:#eef6ff;border-radius:6px;padding:10px}
QLabel#warn,QFrame#panel QLabel#warn {color:#ad5312;font-weight:600}
QFrame#panel QLabel#good {color:#00816e;font-weight:700;font-size:22px}
QFrame#panel QLabel#attention {color:#b2540d;font-weight:700;font-size:22px}
QFrame#panel QLabel#section {font-size:14px;font-weight:600;color:#173958}
QLabel#foot {background:white;padding:8px 12px;border-radius:7px;color:#405f7f}
QTableWidget{alternate-background-color:#f7fafd}
QTableWidget::item{padding:4px;border-bottom:1px solid #eef2f6}
QTabBar::tab:hover{background:#e6f0fb}
QComboBox QAbstractItemView{background:white;selection-background-color:#dceaff;selection-color:#154880}
QToolTip{background:#193955;color:white;padding:5px}
QLabel#brand{font-size:21px;font-weight:700}
QLabel#muted{color:#61758b;font-size:12px}
QLabel#big{font-size:22px;color:#124264;font-weight:700}
QLabel#badge{background:#d6f3ed;color:#006958;padding:5px 10px;border-radius:6px;font-weight:600}
QPushButton,QLineEdit{background:white;border:1px solid #cedce8;border-radius:6px;padding:6px 11px}
QSpinBox,QComboBox{background:white;min-height:28px}


QStackedWidget{background:white}
QPushButton:hover{background:#ecf6ff;border-color:#76a0d8}
QPushButton#go{background:#185bc6;color:white;border-color:#185bc6;font-weight:600}
QPushButton#go:hover{background:#09489d}
QPushButton:disabled,QPushButton#go:disabled{color:#99aabe;border-color:#e0e8f0;background:#edf2f7}
QPlainTextEdit,QTableWidget{border:1px solid #dde5ec;background:white;border-radius:6px;selection-background-color:#e3efff;selection-color:#113554}
QHeaderView::section{background:#eaf1f7;border:none;padding:8px;color:#415976;font-weight:600}
QProgressBar{background:#dce7f2;border:none;border-radius:3px;max-height:6px}
QProgressBar::chunk{background:#0a998c;border-radius:3px}
QTabBar::tab{background:transparent;padding:9px 17px;color:#506782}
QTabBar::tab:selected{color:#1059c0;font-weight:600;border-bottom:3px solid #185bc6}
QTabWidget::pane{border:0} QMenu,QMenu::item{background:white;padding:6px} QMenu::item:selected{background:#deedff}
"""


def icon():
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#1453bd"))
    p.drawRoundedRect(0, 0, 64, 64, 14, 14)
    p.setPen(QPen(QColor("white"), 6, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(14, 32, 27, 45)
    p.drawLine(27, 45, 50, 18)
    p.end()
    return QIcon(pix)


def line(parent):
    l = QHBoxLayout()
    l.setSpacing(9)
    parent.addLayout(l)
    return l


def panel(parent):
    w = QFrame()
    w.setObjectName("panel")
    parent.addWidget(w, 1)
    v = QVBoxLayout(w)
    v.setContentsMargins(15, 10, 15, 10)
    v.setSpacing(4)
    return v


def label(l, t, style=""):
    w = QLabel(t)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(style)
    l.addWidget(w)
    return w


def btn(l, t, fn, cls=""):
    b = QPushButton(t)
    b.setObjectName(cls)
    b.clicked.connect(fn)
    l.addWidget(b)
    return b


def spin(lo, hi, v):
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setValue(v)
    return s


def combo(items):
    w = QComboBox()
    w.addItems(items)
    return w


def table(headers, widths):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(37)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    for i, w in enumerate(widths):
        t.setColumnWidth(i, w)
    t.horizontalHeader().setSectionResizeMode(len(headers) - 1, QHeaderView.Stretch)
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    return t


def cells(t, i, values):
    for col, val in enumerate(values):
        item = QTableWidgetItem(str(val) if val not in ("", None) else "—")
        item.setToolTip(item.text())
        if val in ("合格", "一致"):
            item.setForeground(QColor("#00816e"))
        elif val in ("待复核", "读取异常", "配送超时", "采集异常") or (
            col == 6 and val != "—"
        ):
            item.setForeground(QColor("#b2540d"))
        t.setItem(i, col, item)


def autostart(on=None):
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_READ | (winreg.KEY_SET_VALUE if on is not None else 0),
    ) as k:
        key = "AmazonCheckDesk"
        if getattr(sys, "frozen", False):
            import guardian
            return guardian.startup(on)
        if on:
            exe = Path(sys.executable).with_name("pythonw.exe")
            command = (f'"{sys.executable}" --tray' if getattr(sys, "frozen", False)
                       else f'"{exe}" -s -B -X utf8 "{ROOT / "desk.py"}" --tray')
            winreg.SetValueEx(
                k,
                key,
                0,
                winreg.REG_SZ,
                command,
            )
        elif on is False:
            try:
                winreg.DeleteValue(k, key)
            except FileNotFoundError:
                pass
        try:
            return (sys.executable if getattr(sys, "frozen", False) else str(ROOT)) in winreg.QueryValueEx(k, key)[0]
        except FileNotFoundError:
            return False


import live


async def offline_chrome(pw):
    import tempfile
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        ctx = await lab.launch(pw, persistent=True, profile=Path(tmp))
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await ctx.set_offline(True)
            await page.set_content("<title>AtlasRelay</title><p>Chrome OK</p>")
            if await page.title() != "AtlasRelay":
                raise RuntimeError("Chrome 本地测试页未完成加载")
        finally:
            await ctx.close()


async def check_driver(browser):
    async with lab.async_playwright() as pw:
        if pw.chromium.name != "chromium":
            raise RuntimeError("浏览器驱动不可用")
        if browser:
            await offline_chrome(pw)
    return "Chrome 启动和本地页面读取正常"


class Window(QMainWindow):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.busy = False
        self.cooldown = self.standby = None
        self.active = False
        self.closing = False
        self.quit_all = False
        self.j = None
        self.rows = {}
        self.stream = queue.Queue()
        self.setWindowTitle("星桥 AtlasRelay · 亚马逊作业台")
        self.resize(min(1240, self.screen().availableGeometry().width()), min(820, self.screen().availableGeometry().height()-44))
        self.setMinimumSize(990, 630)
        self.settings = DATA / "settings.json"
        self.cfg, settings_error = preferences.read_settings(self.settings)
        root = QWidget()
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(22, 16, 22, 14)
        v.setSpacing(10)
        nav = QFrame()
        nav.setObjectName("nav")
        v.addWidget(nav)
        l = QHBoxLayout(nav)
        l.setContentsMargins(18, 12, 14, 12)
        l.setSpacing(12)
        mark = label(l, "")
        mark.setPixmap(icon().pixmap(30, 30))
        label(l, "星桥 AtlasRelay", "brand")
        self.region = label(l, "Amazon.fr   /   93120", "muted")
        self.region.setToolTip("亚马逊盘点  v" + VERSION)
        self.badge = label(l, "本地测试 · 不回传", "badge")
        l.addStretch()
        self.hw = label(l, "", "muted")
        self.environment = btn(l, "盘点环境", self.show_environment)
        self.managing = False
        self.settingsbtn = btn(l, "设置", lambda: self.options())
        btn(
            l,
            "结果目录",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(OUT))),
        )
        heading = line(v)
        self.activity = label(heading, "●  就绪", "section")
        self.connection = btn(heading, "", lambda: self.options(2) if self.configured else self.probe())
        self.remote = QCheckBox("设备中心")
        heading.addWidget(self.remote)
        self.autorun = QCheckBox("登录自启")
        heading.addWidget(self.autorun)
        heading.addStretch()
        self.update_btn = btn(heading, f"v{VERSION} · 检查更新", self.manual_update)
        self.update_btn.setVisible(bool(getattr(sys, "frozen", False)))
        self.pending_version = None
        self.update_after = None
        self.checking_update = False
        self.caption = label(heading, "", "muted")
        cards = line(v)
        self.stats = []
        for k in (
            "运行通道",
            "本次速度 · 件/分",
            "有效返回率",
            "完成进度",
            "异常与待复核",
        ):
            card = panel(cards)
            label(card, k, "muted")
            self.stats.append(label(card, "—", {"有效返回率":"good","异常与待复核":"attention"}.get(k, "big")))
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        v.addWidget(self.progress)
        w = QFrame()
        w.setObjectName("panel")
        v.addWidget(w)
        s = QVBoxLayout(w)
        s.setContentsMargins(15, 11, 15, 12)
        l = line(s)
        self.mode = combo(["手动测试", "运营池对照", "正式盘点", "补亚马逊属性"])
        self.mode.setCurrentText(self.cfg["mode"])
        l.addWidget(self.mode)
        self.conf = label(l, "", "muted")
        l.addStretch()
        self.startbtn = btn(l, "开始盘点", self.begin, "go")
        self.pausebtn = btn(l, "暂停", self.pause)
        self.stopbtn = btn(l, "停止", self.stop)
        self.stack = QStackedWidget()
        self.stack.setFixedHeight(68)
        s.addWidget(self.stack)
        for i in range(3):
            pg = QWidget()
            pg.setObjectName("plain")
            self.stack.addWidget(pg)
            l = QHBoxLayout(pg)
            l.setContentsMargins(0, 0, 0, 0)
            if not i:
                self.text = QPlainTextEdit()
                self.text.setPlaceholderText(
                    "粘贴 ASIN，空格或换行分隔。每批最多 10,000 件，自动去重。"
                )
                l.addWidget(self.text)
                btn(l, "导入文件", self.import_file)
                btn(l, "填入示例", lambda: self.text.setPlainText(lab.SAMPLE))
                btn(l, "清空", self.text.clear)
            elif i == 2:
                self.live_shop = combo(["CD1", "CD2", "WT3"])
                l.addWidget(self.live_shop)
                self.live_slots = spin(1, 6, self.cfg["channels"])
                self.gear = combo([f"{name} · {rpm}" for name, rpm in live.PRESETS.items()] + ["自定义"])
                self.live_rpm = spin(1, live.MAX_RPM, 6)
                self.live_rpm.setToolTip("全机共享上限，修改数字可自定义。异常后连续正常盘点 5 分钟才逐步提速。")
                self.gear.currentIndexChanged.connect(self.choose_rate)
                self.live_rpm.valueChanged.connect(self.sync_rate)
                self.live_slots.valueChanged.connect(self.sync_rate)
                self.live_limit = spin(0, 10000, self.cfg["limit"])
                self.live_limit.setMinimumWidth(88)
                self.live_rpm.setMinimumWidth(66)
                self.live_slots.setMinimumWidth(62)
                self.gear.setMinimumWidth(115)
                self.live_rpm.setValue(self.cfg["speed"])
                self.live_shop.setCurrentText(self.cfg["shop"])
                self.live_limit.setSpecialValueText("持续")
                for title, field in [
                    ("并发", self.live_slots),
                    ("档位", self.gear),
                    ("上限（件/分）", self.live_rpm),
                    ("件数", self.live_limit),
                ]:
                    label(l, title)
                    l.addWidget(field)
                btn(l, "一键配对", self.probe)
                l.addStretch()
            else:
                self.shop = combo(["CD1", "CD2"])
                l.addWidget(self.shop)
                self.shop.setCurrentText(self.cfg["shop"])
                self.count = spin(1, 10000, self.cfg["sample"])
                label(l, "抽样件数")
                l.addWidget(self.count)
                label(
                    l,
                    "只读运营池快照，使用店铺配送窗口。确认样本后才访问商品页。",
                    "muted",
                )
                l.addStretch()
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.live_shop.currentTextChanged.connect(self.region_changed)
        l = line(v)
        label(l, "批次")
        self.jobs = QComboBox()
        self.jobs.setMinimumWidth(310)
        self.jobs.setPlaceholderText("暂无批次")
        l.addWidget(self.jobs)
        self.jobs.currentIndexChanged.connect(self.load_job)
        self.resume = btn(l, "续盘", self.resume_job)
        self.retry = btn(l, "重测异常", self.retry_job)
        l.addStretch()
        self.q = QLineEdit()
        self.q.setPlaceholderText("查找 ASIN 或原因")
        self.q.setMaximumWidth(195)
        l.addWidget(self.q)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self.redraw)
        self.q.textChanged.connect(lambda: self.search_timer.start(220))
        self.exportbtn = btn(l, "导出本批", self.export)
        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)
        self.slotsview = table(
            ["通道", "当前 ASIN", "状态", "已用时间", "上次结果"], [90, 175, 125, 109]
        )
        self.tabs.addTab(self.slotsview, "运行监控")
        self.list = table(
            store.HEAD[:8] + ["说明"], [122, 103, 80, 108, 88, 80, 110, 92]
        )
        self.tabs.addTab(self.list, "盘点记录")
        self.tabs.addTab(QWidget(), "异常记录")
        self.tabs.addTab(QWidget(), "对照差异")
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(2000)
        self.tabs.addTab(self.logbox, "运行日志")
        timing = QWidget()
        self.tabs.addTab(timing, "阶段耗时")
        timing_layout = QVBoxLayout(timing)
        timing_layout.setContentsMargins(0, 4, 0, 0)
        self.timing_title = label(timing_layout, "", "section")
        self.timings = table(["阶段", "次数", "平均秒", "P95 秒", "最近秒", "说明"],
                             [155, 68, 80, 80, 80])
        self.timings.verticalHeader().setDefaultSectionSize(28)
        timing_layout.addWidget(self.timings)
        self.views = [self.list]
        for i in (2, 3):
            t = table(store.HEAD[:8] + ["说明"], [122, 103, 80, 108, 88, 80, 110, 92])
            lay = QVBoxLayout(self.tabs.widget(i))
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(t)
            self.views.append(t)
        for t in self.views:
            t.cellDoubleClicked.connect(self.details)
        self.tabs.currentChanged.connect(self.redraw)
        self.status = label(
            v,
            "就绪 · 双击盘点记录查看详情。",
            "foot",
        )
        self.status.setWordWrap(True)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("星桥 AtlasRelay")
        menu = QMenu(self)
        menu.addAction("显示工作台", self.restore)
        menu.addAction("退出工作台与守护", self.exit_all)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda why: (
                self.restore()
                if why in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick)
                else None
            )
        )
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.tick)
        self.clock.start(200)
        self.last_hw = 0
        self.procs = {}
        self.reload()
        self.mode_changed()
        self.connection_state()
        if settings_error:
            self.status.setText(settings_error)
        from device_agent import Agent
        self.pair_timer = QTimer(self)
        self.pair_timer.setInterval(8000)
        self.pair_timer.timeout.connect(self.poll_pair)
        self.agent = Agent(self, VERSION)

    @staticmethod
    def sync_site():
        try:
            host = store.server_host()
            if (DATA / (host + ".dpapi")).is_file():
                live.Client("CD1").call("site", {})
        except Exception:
            pass  # Offline or revoked devices never submit a new pairing request.

    def start_updates(self):
        self.check_timer = QTimer(self)
        self.check_timer.timeout.connect(self.check_update)
        self.check_timer.start(6 * 3600 * 1000)
        self.install_timer = QTimer(self)
        self.install_timer.timeout.connect(self.update_tick)
        self.install_timer.start(1000)
        if (UPDATES / "failed").exists():
            self.agent.notice = "更新失败，已保留旧版"
            self.update_btn.setText("更新失败 · 手动重试")
            self.update_btn.setToolTip("已保留旧版，请检查安装目录写入权限和 updates/error.log")
        else:
            QTimer.singleShot(8000, self.check_update)

    def check_update(self, manual=False):
        if self.checking_update or self.pending_version:
            return
        if not manual and (not self.cfg["auto_update"] or (UPDATES / "failed").exists()):
            return
        self.checking_update = True
        self.update_btn.setText("检查并下载更新…")
        self.update_btn.setEnabled(False)
        def worker():
            try:
                result = updater.prepare(UPDATES, VERSION)
            except Exception as exc:
                result = exc
            self.stream.put(("update", result))
        threading.Thread(target=worker, daemon=True).start()

    def update_result(self, result):
        self.checking_update = False
        self.agent.checked(result)
        self.update_btn.setEnabled(True)
        if isinstance(result, Exception):
            self.update_btn.setText("更新检查失败 · 重试")
            self.update_btn.setToolTip(f"{type(result).__name__} · {str(result)[:160]}")
        elif result:
            self.pending_version = result
            self.update_btn.setText(f"安装 v{result}")
            self.update_btn.setToolTip("已验证签名和文件。点击立即安装，或等待空闲自动更新。")
        else:
            self.update_btn.setText(f"v{VERSION} · 已是最新")
            self.update_btn.setToolTip("点击重新检查 GitHub 正式版")

    def update_blocked(self):
        return (self.active or self.busy or self.managing or self.closing
                or QApplication.activeModalWidget() is not None
                or bool(self.text.toPlainText().strip()))

    def manual_update(self):
        if self.agent.phase:
            return
        if not self.pending_version:
            self.check_update(True)
        elif self.update_blocked():
            QMessageBox.information(self, "更新已就绪", "请先结束任务、关闭设置并保存或清空手动测试清单。")
        elif QMessageBox.question(self, "安装更新", f"安装 v{self.pending_version} 并重启工作台？") == QMessageBox.Yes:
            self.apply_update()

    def update_tick(self):
        if self.agent.maintenance() or self.agent.locked or self.agent.retry_after > time.monotonic():
            self.update_after = None
            return
        if not self.pending_version:
            return
        if self.update_blocked() or not self.cfg["auto_update"] or (UPDATES / "failed").exists():
            self.update_after = None
            self.update_btn.setText(f"待安装 v{self.pending_version}")
            return
        if self.update_after is None:
            self.update_after = time.monotonic() + 30
        left = int(self.update_after - time.monotonic() + 0.999)
        if left > 0:
            self.update_btn.setText(f"v{self.pending_version} · {left} 秒后重启")
        else:
            self.apply_update()

    def apply_update(self, resume=None):
        if self.update_blocked():
            return
        try:
            (UPDATES / "failed").unlink(missing_ok=True)
            updater.handoff(UPDATES, not self.isVisible(), resume)
        except OSError as exc:
            self.pending_version = self.update_after = None
            self.update_result(exc)
            return
        self.install_timer.stop()
        self.quit_all = True
        self.close()
        QApplication.quit()

    def auto_connect(self):
        if self.busy or self.active or not self.isVisible() or QApplication.activeModalWidget():
            return
        if self.configured:
            host = store.server_host()
            if (DATA / (host + ".dpapi")).exists():
                return
            self.probe()
            return
        self.busy = True
        self.buttons()
        self.status.setText("正在连接设备中心 · 局域网优先，核验服务器证书…")

        def finish(result, message):
            self.discovery = None
            self.busy = False
            self.buttons()
            if result:
                try:
                    preferences.configure(*result)
                    self.connection_state()
                    if not self.settings.exists():
                        self.mode.setCurrentIndex(2)
                    self.probe()
                    return
                except (ValueError, OSError) as exc:
                    message = "无法保存连接 · " + str(exc)[:120]
            self.status.setText(message)
        self.discovery = preferences.discover(self, "", finish)

    def connection_state(self):
        self.configured = preferences.connected()
        self.connection.setText("连接设置  ›" if self.configured else "一键配对  ›")
        self.connection.setToolTip("点击一键配对申请授权，审批通过后自动连接。")

    def restore(self):
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        if sys.platform == "win32":
            # STARTF_USESHOWWINDOW can hide the first native window even when
            # Qt thinks show() succeeded. Recheck the actual HWND on restore.
            import ctypes
            hwnd = ctypes.c_void_p(int(self.winId()))
            user32 = ctypes.windll.user32
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        self.raise_()
        self.activateWindow()

    def changeEvent(self, e):
        super().changeEvent(e)
        if (
            e.type() == QEvent.WindowStateChange
            and self.isMinimized()
            and hasattr(self, "tray")
            and self.tray.isVisible()
            and self.cfg.get("tray", True)
        ):
            QTimer.singleShot(0, lambda: self.hide() if self.isMinimized() else None)

    def choose_rate(self, index):
        rates = list(live.PRESETS.values())
        if 0 <= index < len(rates):
            self.live_slots.setValue(live.preset_slots(index, self.mode.currentIndex() == 3))
            self.live_rpm.setValue(rates[index])
            self.sync_rate()
        else:
            self.live_rpm.setFocus()
            self.live_rpm.selectAll()

    def sync_rate(self):
        attributes = self.mode.currentIndex() == 3
        rpm = self.live_rpm.value()
        self.gear.blockSignals(True)
        self.gear.setCurrentIndex(live.gear_index(rpm, self.live_slots.value(), attributes))
        self.gear.blockSignals(False)
        if attributes:
            self.idle_channels()
            self.conf.setText(f"补属性 · {self.live_slots.value()} 路 · {live.start_rate(rpm)} 件/分起步 · 上限 {rpm} 件/分")
        elif self.mode.currentIndex() == 2:
            self.idle_channels()
            mode = ("轮流读页", "双页交错", "三页交错")[live.read_limit(rpm, self.live_slots.value()) - 1]
            self.conf.setText(f"{mode} · {live.start_rate(rpm)} 件/分起步 · 最短间隔 {60/rpm:.2f} 秒")

    def idle_channels(self):
        if not self.active and hasattr(self, "slotsview"):
            self.slotsview.setRowCount(self.live_slots.value() if self.mode.currentIndex() >= 2 else self.cfg["slots"])

    def region_changed(self):
        wt = self.mode.currentIndex() >= 2 and self.live_shop.currentText()=="WT3"
        self.region.setText("Amazon.es   /   Portugal" if wt else "Amazon.fr   /   93120")
        self.badge.setText(("正式队列 · 回传 Worten" if wt else "正式队列 · 回传 CD")
                           if self.mode.currentIndex()>=2 else "本地测试 · 不回传")

    def mode_changed(self):
        i = self.mode.currentIndex()
        self.stack.setCurrentIndex(min(i, 2))
        previous = getattr(self, "_last_mode", None)
        if previous in (2, 3) and previous != i:
            if previous == 3:
                self.cfg.update(attr_slots=self.live_slots.value(), attr_speed=self.live_rpm.value(), attr_limit=self.live_limit.value())
            else:
                self.cfg.update(channels=self.live_slots.value(), speed=self.live_rpm.value(),
                                limit=self.live_limit.value())
        if i == 3:
            self.live_slots.setValue(self.cfg["attr_slots"])
            self.live_rpm.setValue(self.cfg.get("attr_speed", 10))
            self.live_limit.setValue(self.cfg.get("attr_limit", 0))
        elif previous == 3:
            self.live_slots.setValue(self.cfg["channels"])
            self.live_rpm.setValue(self.cfg["speed"])
            self.live_limit.setValue(self.cfg["limit"])
        self._last_mode = i
        self.live_slots.setEnabled(True)
        self.gear.setToolTip("档位同时调整并发和速度上限，所有通道共享上限")
        self.idle_channels()
        if not self.busy:
            self.status.setText([
                "粘贴 ASIN 或导入 TXT、CSV、XLSX，重复商品会自动合并。测试结果只保存在本机。",
                "先读取运营池快照，确认样本后再访问商品页。不会领取正式任务。",
                "先点击一键配对。正式盘点与影刀共用队列，回传可能触发调价、补货、清零或下架。",
                "只领取本店补属性任务。回传会更新图文和供货信息，业务系统可能淘汰新品、清零或下架。",
            ][i])
        self.region_changed()
        self.startbtn.setToolTip("Chrome 断开后最多自动恢复 3 次。如需结束盘点，请点「停止」。" if i >= 2 else "")
        if i >= 2:
            self.startbtn.setText("启动补属性" if i == 3 else "启动正式盘点")
            self.sync_rate()
            return
        self.startbtn.setText("读取样本" if i else "开始盘点")
        self.conf.setText(
            f"新批次  {self.cfg['slots']} 路  ·  {self.cfg['rpm']} 页/分  ·  "
            + ("店铺时效" if i else f"{self.cfg['days']} 天配送")
        )

    def options(self, page=0):
        current = dict(self.cfg, shop=self.live_shop.currentText(), channels=self.live_slots.value(),
                       limit=self.live_limit.value(), speed=self.live_rpm.value(), sample=self.count.value())
        if self.mode.currentIndex() == 3:
            current.update(channels=self.cfg["channels"], limit=self.cfg["limit"], speed=self.cfg["speed"],
                           attr_slots=self.live_slots.value(), attr_limit=self.live_limit.value(), attr_speed=self.live_rpm.value())
        dlg = preferences.Preferences(self, current, autostart, page)
        if dlg.exec():
            enabled = not self.cfg["auto_update"] and dlg.result_cfg["auto_update"]
            self.cfg = dlg.result_cfg
            if enabled and hasattr(self, "check_timer"):
                self.check_update()
            self.live_shop.setCurrentText(self.cfg["shop"])
            self.shop.setCurrentText(self.cfg["shop"])
            self.count.setValue(self.cfg["sample"])
            self.live_slots.setValue(self.cfg["channels"])
            self.live_limit.setValue(self.cfg["limit"])
            self.live_rpm.setValue(self.cfg["speed"])
            self.connection_state()
            self.mode_changed()
            if dlg.pending_site:
                self.probe()
                return
            self.status.setText("已保存设置 · 已沿用旧版配对" if dlg.imported else "已保存设置 · 新批次使用新参数，启动模式在下次打开时生效。")

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入 ASIN", "", "清单 (*.xlsx *.csv *.txt)"
        )
        if path:
            ids = store.read_ids(path)
            self.text.setPlainText("\n".join(ids))
            self.status.setText(f"已导入 {len(ids)} 件，已去重")

    def export(self):
        fn, _ = QFileDialog.getSaveFileName(
            self, "导出", str(OUT / f"盘点{self.j}.csv"), "CSV (*.csv)"
        )
        if fn:
            self.db.export(self.j, fn)
            self.status.setText("已导出 " + fn)

    def reload(self, job_id=None):
        self.jobs.blockSignals(True)
        self.jobs.clear()
        for j, ts, name in self.db.jobs():
            self.jobs.addItem(f"#{j}   {ts}   {name}", j)
        # A QComboBox with a placeholder stays at -1 after adding items.
        index = self.jobs.findData(job_id) if job_id is not None else 0
        self.jobs.setCurrentIndex(index if self.jobs.count() else -1)
        self.jobs.blockSignals(False)
        self.load_job()
        if job_id is not None and self.j != job_id:
            raise ValueError("未加载新建批次，请重新打开工作台后再试")

    def load_job(self):
        self.j = self.jobs.currentData()
        self.rows = {a: (b, r) for a, b, r in self.db.rows(self.j)}
        self.stage_rows = deque((r["stages"] for _, r in self.rows.values()
                                 if r and r.get("stages")), maxlen=100)
        self.recent_valid = deque()
        self.done = sum(r is not None for b, r in self.rows.values())
        self.errors = sum(
            r is not None and r["result"] == "error" for b, r in self.rows.values()
        )
        self.warn = sum(self.warning(r) for b, r in self.rows.values() if r)
        self.parameters = self.db.config(self.j) if self.j else self.cfg
        self.idle_channels()
        self.slots = {}
        self.last = {}
        self.started = 0
        self.session = 0
        self.outcomes = dict(business=0, read=0, report=0)
        self.rate = 0
        self.logbox.setPlainText(
            "\n".join(
                ts + "   " + msg
                for ts, msg in self.db.conn.execute(
                    "SELECT at,msg FROM log WHERE job=? ORDER BY rowid", (self.j,)
                )
            )
        )
        if self.j:
            if self.parameters.get("live"):
                self.status.setText(
                    f"正式批次 #{self.j} · {self.parameters['shop']} · 已记录 {self.done} 件 · 当前未运行"
                )
            else:
                self.status.setText(
                    f"已载入批次 #{self.j} · {self.parameters['slots']} 路 · {self.parameters['rpm']} 页/分 · 配送 {self.parameters['days']} 天 · 未完成 {len(self.rows) - self.done} 件"
                )
        for tableview in self.views:
            tableview.horizontalHeaderItem(6).setText(
                "平台回传" if self.parameters.get("live") else "对照"
            )
        self.tabs.setTabEnabled(3, not self.parameters.get("live"))
        self.tabs.setTabEnabled(5, bool(self.parameters.get("live")))
        self.q.clear()
        self.redraw()
        self.buttons()
        self.numbers()

    def buttons(self):
        for w in [self.connection, self.mode, self.stack, self.settingsbtn, self.startbtn, self.jobs, self.environment]:
            w.setEnabled(not self.busy)
        self.resume.setEnabled(not self.busy and self.done < len(self.rows))
        self.retry.setEnabled(
            not self.busy and self.warn > 0 and not self.parameters.get("live")
        )
        self.exportbtn.setEnabled(bool(self.rows))
        self.pausebtn.setEnabled(self.active and not self.ctl.stop.is_set())
        self.stopbtn.setEnabled(self.active and not self.ctl.stop.is_set())

    def warning(self, r):
        return r["result"] == "error" or r["label"] == "待复核"

    def details(self, i, col):
        cell = self.sender().item(i, 0)
        a = cell.data(Qt.UserRole) or cell.text()
        b, r = self.rows[a]
        diag = QMessageBox(self)
        diag.setTextFormat(Qt.PlainText)
        diag.setWindowTitle(a)
        diag.setText(
            "\n".join(
                str(h) + "    " + str(v)[:240]
                for h, v in zip(store.HEAD, store.flat(a, b, r))
                if v != ""
            )
        )
        if r and r.get("stages"):
            diag.setDetailedText("\n".join(f"{name}    {r['stages'][key]:.3f} 秒"
                                for key, name in live.STAGES.items() if key in r["stages"]))
        diag.exec()

    def timing_summary(self):
        samples = self.stage_rows
        title = f"最近 {len(samples)} 件 · P95 表示 95% 的样本不超过该耗时"
        if self.active and time.monotonic() - self.started >= 300:
            title += f"    近 5 分钟有效回传 {len(self.recent_valid)/5:.1f} 件/分"
        self.timing_title.setText(title if samples else "等待正式盘点回传 · 旧版批次没有阶段数据")
        notes = {
            "queue": "等待其他通道让出领取位置，通道间有重叠",
            "pace": "含限速、保护、待机和空页准备",
            "guardWait": "调度到点时仍需等待前页检查的时间",
            "prepare": "在等待期间创建空白页，不访问商品",
            "claim": "含平台网络与服务处理",
            "tab": "已提前准备好时接近零",
            "guard": "从开始访问到通过初检或中断",
            "overlap": "仅统计提前放行的页面，包含等待文档解析和再次检查的时间",
            "read": "含页面稳定、完整读取及判定",
            "report": "含回传重试",
            "total": "不含排队、调度和提前建页",
            "interval": "相邻两次访问，含空闲；20 件/分约 3 秒",
        }
        self.timings.setRowCount(len(live.STAGES))
        for i, (key, name) in enumerate(live.STAGES.items()):
            values = [s[key] for s in samples if key in s]
            n = len(values)
            stats = ([f"{x:.3f}" for x in (sum(values)/n, sorted(values)[ceil(.95*n)-1], values[-1])]
                     if n else ["—"]*3)
            cells(self.timings, i, [name, n, *stats, notes[key]])

    def redraw(self):
        idx = self.tabs.currentIndex()
        if idx == 5:
            self.timing_summary()
        self.q.setVisible(idx in (1, 2, 3))
        if idx not in [1, 2, 3]:
            return
        t = self.views[idx - 1]
        t.setRowCount(0)
        for a, (b, r) in self.rows.items():
            if r:
                self.showrow(a, b, r)

    def showrow(self, a, b, r):
        idx = self.tabs.currentIndex()
        if (
            idx not in [1, 2, 3]
            or (idx == 2 and not self.warning(r))
            or (idx == 3 and (not b or store.diff(b, r) == "一致"))
        ):
            return
        vals = store.flat(a, b, r)
        if self.q.text().lower() not in " ".join(map(str, vals)).lower():
            return
        t = self.views[idx - 1]
        i = t.rowCount()
        t.insertRow(i)
        cells(t, i, vals[:8] + [vals[10]])
        t.item(i, 0).setData(Qt.UserRole, a)

    def show_environment(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("盘点环境")
        layout = QVBoxLayout(dlg)
        wt = self.mode.currentIndex() >= 2 and self.live_shop.currentText()=="WT3"
        label(layout, "独立 Chrome  ·  " + self.region.text(), "brand")
        label(layout, "卖家精灵  ·  " + lab.seller_status(), "badge")
        label(layout, "独立保存配送地区和扩展。请勿在盘点环境中登录个人账号。")
        label(layout, "检查地区只访问首页。安装扩展需在 Chrome 中确认，完成后关闭浏览器。")
        btn(layout, "离线自检  ·  测试 Chrome 启动和本地页面读取", lambda: dlg.done(5))
        actions = line(layout)
        btn(actions, "检查地区", lambda: dlg.done(1), "go")
        btn(actions, "卖家精灵商店", lambda: dlg.done(2))
        btn(actions, "管理扩展", lambda: dlg.done(3))
        btn(actions, "手动设置地区", lambda: dlg.done(4))
        action = dlg.exec()
        if not action:
            return
        self.managing = self.busy = True
        self.buttons()
        self.status.setText("正在检查 Chrome…" if action == 5 else "正在检查地区…" if action == 1 else "请在盘点 Chrome 中操作，完成后关闭该窗口")

        def work():
            try:
                msg = asyncio.run(check_driver(True) if action == 5 else lab.manage_environment(action,wt))
            except Exception as exc:
                msg = "环境检查未完成 · " + runner.short(exc)
            msg += " · 卖家精灵" + lab.seller_status()
            try:
                with (DATA / "chrome-check.log").open("a", encoding="utf8") as f:
                    print(now(), msg, file=f)
            finally:
                self.stream.put(("utility_end", msg))

        self.thread = threading.Thread(target=work)
        self.thread.start()

    def poll_pair(self):
        if time.monotonic() >= self.pair_until or self.active or self.closing:
            self.pair_timer.stop()
            if not self.busy:
                self.status.setText("配对等待已结束 · 可点击一键配对重新申请")
            return
        if self.busy or QApplication.activeModalWidget():
            return
        if not preferences.connected() or store.server_host() != self.pair_host:
            self.pair_timer.stop()
            return
        self.verify_pair()

    def probe(self):
        if self.busy or self.active:
            return
        self.pair_timer.stop()
        if not preferences.connected():
            self.auto_connect()
            return
        self.pair_host = store.server_host()
        self.pair_until = time.monotonic() + 590
        self.verify_pair()

    def verify_pair(self):
        shop = self.live_shop.currentText()
        self.busy = True
        self.buttons()
        if not self.pair_timer.isActive():
            self.status.setText("验证设备 · 不领取任务")

        def verify():
            try:
                code = live.Client(shop).check_pairing()
                msg = f"星桥设备中心已配对 · {live.routes.channel()} · {live.NAME} · {code} · 盘点和补属性共用"
            except live.PendingPair as exc:
                self.stream.put(("pair_wait", str(exc)))
                return
            except Exception as exc:
                msg = runner.short(exc)
            self.stream.put(("pair_done", msg))

        threading.Thread(target=verify, daemon=True).start()

    def begin(self):
        if self.mode.currentIndex() and not preferences.connected():
            self.options(2)
            return
        if self.mode.currentIndex() >= 2:
            attributes = self.mode.currentIndex() == 3
            shop = self.live_shop.currentText()
            cfg = dict(
                self.cfg, attributes=attributes, slots=self.live_slots.value(), rpm=self.live_rpm.value()
            )
            limit = self.live_limit.value()
            qty = f"最多 {limit} 件" if limit else "持续领取"
            if (
                QMessageBox.question(
                    self,
                    "确认补亚马逊属性" if attributes else "确认正式盘点",
                    f"{shop} · {cfg['slots']} 路 · 上限 {cfg['rpm']} 件/分 · {qty}\n只领取补属性任务。业务系统可能淘汰新品、清零或下架。" if attributes else
                    f"{shop} · {cfg['slots']} 路 · {live.start_rate(cfg['rpm'])} 起步，上限 {cfg['rpm']} 件/分 · {qty}\n将领取真实任务并回传 {shop}，可能触发改价、补货、清零或下架。",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                == QMessageBox.Yes
            ):
                job_id = live.create(self.db, shop, cfg, limit)
                try:
                    if attributes:
                        self.cfg.update(attr_slots=self.live_slots.value(), attr_speed=cfg["rpm"], attr_limit=limit, shop=shop)
                    else:
                        self.cfg.update(channels=cfg["slots"], speed=cfg["rpm"], limit=limit, shop=shop)
                    preferences.save_settings(self.settings, self.cfg)
                except OSError:
                    self.logbox.appendPlainText("本次档位生效，但未能保存到下次启动")
                self.reload(job_id)
                self.start()
            return
        if self.mode.currentIndex() == 0:
            try:
                codes = store.codes(self.text.toPlainText())
            except ValueError as exc:
                QMessageBox.warning(self, "检查 ASIN", str(exc))
                return
            self.confirm(
                "手动测试",
                dict(self.cfg),
                dict.fromkeys(codes, {}),
            )
            return
        name = self.shop.currentText()
        count = self.count.value()
        self.busy = True
        self.buttons()
        self.status.setText("只读获取运营池快照…")

        def read():
            try:
                self.stream.put(("snapshot", (name, store.snapshot(name, count))))
            except Exception as e:
                self.stream.put(("utility_end", "取样失败 · " + runner.short(e)))

        threading.Thread(target=read, daemon=True).start()

    def confirm(self, name, cfg, items):
        note = ""
        if any(items.values()):
            counts = [
                sum(x.get("result") == s for x in items.values())
                for s in ("ok", "empty", "late")
            ]
            note = f"\n原记录   合格 {counts[0]}   缺货或缺项 {counts[1]}   超时 {counts[2]}\n对照使用历史快照，可能与当前页面不同。"
        if (
            QMessageBox.question(
                self,
                "确认测试",
                f"{name} · {len(items)} 件\n{cfg['slots']} 路 · 每分钟最多 {cfg['rpm']} 页 · 配送 {cfg['days']} 天"
                + note
                + "\n\n将访问 Amazon.fr，只保存在本机。开始吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            job_id = self.db.create(name, cfg, items)
            self.reload(job_id)
            self.start()
        else:
            self.status.setText("已取消 · 未启动盘点")

    def retry_job(self):
        self.confirm(
            f"复测 #{self.j}",
            dict(self.parameters),
            {a: b for a, (b, r) in self.rows.items() if r and self.warning(r)},
        )

    def resume_job(self):
        if (
            QMessageBox.question(
                self,
                "续盘",
                f"只处理剩余 {len(self.rows) - self.done} 件。请确认异常已解除。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.start()

    def start(self):
        if self.j is None or self.jobs.currentData() != self.j:
            self.status.setText("未选中有效批次，未启动盘点。请重新选择批次。")
            return
        self.cooldown = None
        self.agent.restart_config = None
        self.agent.locked = False
        self.agent.attention = False
        self.standby = None
        self.ctl = runner.Control()
        self.ctl.guard_memory = self.agent.buf
        if self.agent.buf is not None:
            self.agent.buf[0:2] = bytes(2)
        self.ctl.interactive = True
        self.busy = self.active = True
        if self.parameters.get("live"):
            self.agent.task_config = {k:self.parameters[k] for k in ("shop","slots","rpm","limit")}
            if self.parameters.get("attributes"):
                self.agent.task_config["kind"] = "attributes"
        self.slotsview.setRowCount(self.parameters["slots"])
        self.started = time.monotonic()
        self.session = 0
        self.outcomes = dict(business=0, read=0, report=0)
        self.rate = 0
        self.buttons()
        self.tabs.setCurrentIndex(0)
        self.status.setText("启动 Chrome…")
        j = self.j
        execute = live.execute if self.parameters.get("live") else runner.execute

        def work():
            try:
                msg = asyncio.run(
                    execute(j, self.ctl, lambda k, v: self.stream.put((k, v)))
                )
            except Exception as e:
                msg = "运行失败 · " + runner.short(e)
            self.stream.put(("end", msg))

        self.thread = threading.Thread(target=work)
        self.thread.start()

    def pause(self):
        if self.agent.buf is not None:
            self.agent.buf[1] = 1
        if self.ctl.pause.is_set():
            self.agent.attention = False
            self.ctl.pause.clear()
            if self.agent.buf is not None:
                self.agent.buf[1] = 0
            self.pausebtn.setText("暂停")
            self.status.setText("继续盘点")
        else:
            self.ctl.pause.set()
            self.pausebtn.setText("继续")
            self.status.setText("暂停新任务 · 已打开的商品处理完后等待")

    def stop(self):
        if self.agent.buf is not None:
            self.agent.buf[1] = 1
        self.ctl.stop.set()
        self.buttons()
        self.status.setText("停止中 · 等待在途页面结束，进度逐件保存")

    def exit_all(self):
        self.quit_all = True
        self.close()
        if not self.closing:
            self.quit_all = False

    def closeEvent(self, e):
        if self.agent.buf is not None and self.tray.isVisible() and not self.quit_all and not self.closing:
            e.ignore()
            self.hide()
            self.tray.showMessage("AtlasRelay", "已留在托盘运行。要完全关闭，请右键选择退出工作台与守护。")
            return
        if getattr(self, "discovery", None) is not None:
            self.discovery.stop()
        if self.managing:
            e.ignore()
            self.status.setText("请先关闭盘点 Chrome 或等待地区检查结束")
            return
        if self.active:
            e.ignore()
            if (
                not self.closing
                and QMessageBox.question(
                    self, "正在盘点", "停止并保存后退出？最小化可在托盘继续运行。"
                )
                == QMessageBox.Yes
            ):
                self.closing = True
                self.stop()
            return
        self.clock.stop()
        if self.agent.buf is not None:
            self.agent.buf[2] = 1
        self.tray.hide()
        self.db.conn.close()
        e.accept()

    def numbers(self):
        if self.active:
            state = ("正在停止" if self.ctl.stop.is_set() else "已暂停" if self.ctl.pause.is_set()
                     else "退避等待" if self.cooldown else "自动待机" if self.standby and not self.slots else "盘点中")
        else:
            state = "处理中" if self.busy else "就绪"
        self.activity.setText("●  " + state)
        self.caption.setText((f"当前批次  #{self.j}" if self.active else f"历史批次  #{self.j}") +
                             f"    ·    {self.parameters['slots']} 路    ·    上限 {self.parameters['rpm']} 件/分"
                             if self.j else "尚无记录    ·    启动后自动保存进度")
        self.q.setVisible(self.tabs.currentIndex() in (1, 2, 3))
        if self.active and self.session:
            self.rate = self.session * 60 / max(1, time.monotonic() - self.started)
        total = len(self.rows)
        for w, val in zip(
            self.stats,
            [
                f"{len(self.slots)} / {self.slotsview.rowCount()}",
                f"{self.rate:.1f}" if self.rate else "—",
                f"{100 * (self.done - self.errors) / self.done:.1f}%"
                if self.done
                else "—",
                f"{self.done:,} / {total:,}" if self.j else "—",
                str(self.warn),
            ],
        ):
            w.setText(val)
        if self.parameters.get("live"):
            limit = self.parameters.get("limit")
            self.stats[3].setText(
                f"{self.done} / {limit}" if limit else f"{self.done} 件"
            )
            self.progress.setRange(0, 0 if self.active and not limit else 100)
            self.progress.setValue(int(100 * self.done / max(limit or total, 1)))
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(int(100 * self.done / max(total, 1)))
        self.progress.setVisible(bool(self.j) and state != "自动待机")
        if self.tabs.currentIndex() == 0:
            for i in range(self.slotsview.rowCount()):
                idle = "等待" if state == "盘点中" else state if self.active else "空闲"
                a, k, t = self.slots.get(i, ("", idle, 0))
                old = self.slotsview.item(i, 2)
                last = self.slotsview.item(i, 4)
                if not a and old and last and old.text() == k and last.text() == (self.last.get(i) or "—"):
                    continue
                cells(
                    self.slotsview,
                    i,
                    [
                        f"{i + 1:02}",
                        a,
                        k,
                        f"{time.monotonic() - t:.1f} 秒" if a else "",
                        self.last.get(i, ""),
                    ],
                )

    def tick(self):
        while self.recent_valid and self.recent_valid[0] < time.monotonic() - 300:
            self.recent_valid.popleft()
        if time.monotonic() - self.last_hw > 2:
            if self.active and self.tabs.currentIndex() == 5:
                self.timing_summary()
            self.last_hw = time.monotonic()
            self.hw.setText(
                f"本机 CPU  {psutil.cpu_percent():.0f}%     内存  {psutil.virtual_memory().percent:.0f}%"
            )
        while not self.stream.empty():
            k, v = self.stream.get()
            if k == "update":
                self.update_result(v)
            elif k == "snapshot":
                self.busy = False
                self.buttons()
                name, (items, days) = v
                self.confirm(name + " 对照", dict(self.cfg, days=days), items)
            elif k == "row":
                a, r = v
                b = self.rows.get(a, ({}, None))[0]
                self.rows[a] = (b, r)
                if r.get("stages"):
                    self.stage_rows.append(r["stages"])
                    if r["result"] != "error":
                        self.recent_valid.append(time.monotonic())
                    if self.tabs.currentIndex() == 5:
                        self.timing_summary()
                self.session += 1
                if r.get("outcome") in self.outcomes:
                    self.outcomes[r["outcome"]] += 1
                self.done += 1
                self.warn += self.warning(r)
                self.errors += r["result"] == "error"
                self.last[r["slot"] - 1] = (
                    r.get("asin", a)
                    + "   "
                    + r["label"]
                    + (" · 已登记下架" if r.get("ack") == "已登记下架" else "")
                    + "   "
                    + str(r["sec"])
                    + " 秒"
                )
                self.showrow(a, b, r)
            elif k == "log":
                self.logbox.appendPlainText(now() + "   " + v)
            elif k == "slot":
                i, a, state = v
                if a:
                    self.slots[i] = (a, state, time.monotonic())
                else:
                    self.slots.pop(i, None)
            elif k == "attention":
                self.agent.attention = True
                self.pausebtn.setText("继续")
                self.status.setText(v)
                if not self.isVisible() and self.tray.isVisible():
                    self.tray.showMessage("盘点已暂停", v)
            elif k == "cooldown":
                self.cooldown = v
            elif k == "standby":
                self.standby = v
            elif k == "status":
                if not self.ctl.stop.is_set() and not self.ctl.pause.is_set():
                    self.status.setText(v)
            elif k in ("pair_wait", "pair_done"):
                self.busy = False
                self.buttons()
                self.status.setText(v)
                if k == "pair_wait":
                    self.pair_timer.start()
                else:
                    self.pair_timer.stop()
            elif k == "utility_end":
                # Pairing, Chrome checks and sampling have no task controller.
                self.managing = self.busy = False
                self.buttons()
                self.status.setText(v)
                if not self.isVisible() and self.tray.isVisible():
                    self.tray.showMessage("星桥 AtlasRelay", v)
            elif k == "end":
                if self.agent.buf is not None:
                    self.agent.buf[0] = 0
                if self.parameters.get("live") and not v.startswith(("已停止 ·", "本轮结束 ·")):
                    self.agent.locked = True
                self.managing = False
                self.active = self.busy = False
                self.agent.ended(v)
                self.cooldown = self.standby = None
                self.idle_channels()
                self.slots.clear()
                self.buttons()
                self.pausebtn.setText("暂停")
                self.status.setText(v)
                if not self.isVisible() and self.tray.isVisible():
                    self.tray.showMessage("星桥 AtlasRelay", v)
                if self.closing:
                    QTimer.singleShot(0, self.close)
        if self.active and self.cooldown and not self.ctl.pause.is_set() and not self.ctl.stop.is_set():
            why, until = self.cooldown
            left = int(until - time.monotonic() + 0.999)
            if left > 0:
                self.status.setText(f"{why} · 全部通道暂缓领取 · 剩余 {left} 秒")
            else:
                self.cooldown = None
                self.status.setText("退避结束 · 等待平台派发任务")
        elif self.active and self.standby and not self.ctl.pause.is_set() and not self.ctl.stop.is_set():
            why, until = self.standby
            left = max(0, int(until - time.monotonic() + 0.999))
            wait = f"{left} 秒后检查平台" if left else "等待平台响应"
            self.status.setText(f"{why} · {wait} · 领取到任务后自动继续")
        self.numbers()



def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    os.chdir(ROOT)
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        # Chrome and Node must use the Windows DLL search path, not the bundle.
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    runtime = ROOT / "runtime"
    runtime.mkdir(exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(runtime)
    DATA.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    if getattr(sys, "frozen", False) and sys.argv[1:2] == ["--install-update"]:
        return updater.installer(UPDATES, VERSION, sys.argv[2:])
    import guardian
    if sys.argv[1:] == ["--check-attributes"]:
        for shop in ("CD1", "CD2"):
            live.enrichment.Queue(live.Client(shop)).probe()
        return 0
    child = sys.argv[1:2] == ["--workbench"]
    if child:
        if not os.environ.get(guardian.CHANNEL):
            return 1
        del sys.argv[1]
    elif (getattr(sys, "frozen", False) and sys.platform=="win32" and
          sys.argv[1:] not in (["--self-check"],["--check-chrome"])):
        leader = QLockFile(str(DATA / "guardian.lock"))
        leader.setStaleLockTime(0)
        if not leader.tryLock(100):
            if "--tray" not in sys.argv:
                (DATA / "show").touch()
            return 0
        return guardian.run(sys.argv[1:])
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(icon())
    if sys.argv[1:] in (["--self-check"], ["--check-chrome"]):
        # No website or CD calls. Chrome checks use a disposable profile.
        try:
            import openpyxl
            from zoneinfo import ZoneInfo
            ZoneInfo("Europe/Paris")
            asyncio.run(check_driver("--check-chrome" in sys.argv))
            win = Window(store.History(":memory:"))
            test_id = live.create(win.db, "CD1", dict(win.cfg, slots=2, rpm=15))
            win.reload(test_id)
            if win.j != test_id or not win.parameters.get("live"):
                raise RuntimeError("正式批次加载失败")
            for index in (0, 1, 2, 3):
                win.mode.setCurrentIndex(index)
                win.tick()
            dialog = preferences.Preferences(win, win.cfg, lambda: False)
            dialog.adjustSize()
            dialog.reject()
            win.close()
            (DATA / "self-check.log").write_text("OK " + VERSION, encoding="utf8")
            return 0
        except Exception:
            (DATA / "self-check.log").write_text(traceback.format_exc(), encoding="utf8")
            return 1
    lock = QLockFile(str(DATA / "window.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(50):
        if sys.platform == "win32":
            import ctypes
            owner = lock.getLockInfo()
            if owner and owner[0] > 0:
                ctypes.windll.user32.AllowSetForegroundWindow(owner[0])
        (DATA / "show").touch()
        return

    def err(cls, value, tb):
        with (DATA / "error.log").open("a", encoding="utf8") as f:
            traceback.print_exception(cls, value, tb, file=f)
        QMessageBox.warning(None, "盘点提示", str(value)[:300])

    sys.excepthook = err
    win = Window(store.History())
    if win.configured and not live.routes.PROFILE:
        threading.Thread(target=win.sync_site, daemon=True).start()
    if getattr(sys, "frozen", False):
        win.start_updates()

    def show():
        if (DATA / "show").exists():
            (DATA / "show").unlink(missing_ok=True)
            win.restore()

    check = QTimer()
    check.timeout.connect(show)
    check.start(700)
    if "--tray" not in sys.argv or not win.tray.isVisible():
        win.restore()
    if len(sys.argv) == 1:
        QTimer.singleShot(100, win.auto_connect)
    if sys.argv[1:] == ["--live-cd1"]:
        win.mode.setCurrentIndex(2)
        win.live_shop.setCurrentText("CD1")
        win.live_rpm.setValue(min(6, win.live_rpm.value()))
        QTimer.singleShot(0, win.begin)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
