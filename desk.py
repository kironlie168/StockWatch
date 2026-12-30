import sys, os, time, asyncio, threading, queue, json, traceback
from pathlib import Path

# Start directly with the base interpreter on Windows. The uv redirector
# causes sandboxed Chrome to exit before its first tab on this PC.
if sys.platform == "win32" and sys.prefix == sys.base_prefix:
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
import store, runner, lab
from store import DATA, OUT, ROOT, now

STYLE = """
QWidget {font: 10pt "Microsoft YaHei UI";color:#162e48;background:#f1f5f9;}
QFrame#panel,QFrame#panel QLabel,QFrame#panel QWidget#plain {background:white;border-radius:9px}
QLabel#brand{font-size:21px;font-weight:700}
QLabel#muted{color:#61758b;font-size:12px}
QLabel#big{font-size:22px;color:#124264;font-weight:700}
QLabel#badge{background:#d6f3ed;color:#006958;padding:5px 10px;border-radius:6px;font-weight:600}
QPushButton,QSpinBox,QLineEdit,QComboBox{background:white;border:1px solid #cedce8;border-radius:6px;padding:6px 11px}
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
        if on:
            exe = Path(sys._base_executable).with_name("pythonw.exe")
            winreg.SetValueEx(
                k,
                key,
                0,
                winreg.REG_SZ,
                f'"{exe}" -s -B -X utf8 "{ROOT / "desk.py"}" --tray',
            )
        elif on is False:
            try:
                winreg.DeleteValue(k, key)
            except FileNotFoundError:
                pass
        try:
            return str(ROOT) in winreg.QueryValueEx(k, key)[0]
        except FileNotFoundError:
            return False


import live


class Window(QMainWindow):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.busy = False
        self.active = False
        self.closing = False
        self.j = None
        self.rows = {}
        self.stream = queue.Queue()
        self.setWindowTitle("亚马逊盘点")
        self.resize(1190, 800)
        self.setMinimumSize(1030, 675)
        self.cfg = dict(slots=4, rpm=12, days=5, recycle=40, light=False)
        self.settings = DATA / "settings.json"
        if self.settings.exists():
            self.cfg.update(json.loads(self.settings.read_text("utf8")))
        self.cfg["light"] = False
        root = QWidget()
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(22, 16, 22, 14)
        v.setSpacing(10)
        l = line(v)
        label(l, "亚马逊盘点", "brand")
        label(l, "V2.8   /   Amazon.fr   /   93120", "muted")
        self.badge = label(l, "本地测试 · 不回传", "badge")
        l.addStretch()
        self.hw = label(l, "", "muted")
        self.environment = btn(l, "盘点环境", self.show_environment)
        self.managing = False
        self.settingsbtn = btn(l, "运行设置", self.options)
        btn(
            l,
            "结果目录",
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(OUT))),
        )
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
            self.stats.append(label(card, "—", "big"))
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        v.addWidget(self.progress)
        w = QFrame()
        w.setObjectName("panel")
        v.addWidget(w)
        s = QVBoxLayout(w)
        s.setContentsMargins(15, 11, 15, 12)
        l = line(s)
        self.mode = combo(["手动测试", "运营池对照", "正式盘点"])
        self.mode.setCurrentIndex(2)
        l.addWidget(self.mode)
        self.conf = label(l, "", "muted")
        l.addStretch()
        self.startbtn = btn(l, "开始盘点", self.begin, "go")
        self.pausebtn = btn(l, "暂停", self.pause)
        self.stopbtn = btn(l, "停止", self.stop)
        self.stack = QStackedWidget()
        self.stack.setFixedHeight(65)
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
                self.live_shop = combo(["CD1", "CD2"])
                l.addWidget(self.live_shop)
                self.live_slots = spin(1, 6, 2)
                self.gear = combo([f"{name} · {rpm}" for name, rpm in live.PRESETS.items()] + ["自定义"])
                self.live_rpm = spin(1, live.MAX_RPM, 6)
                self.live_rpm.setToolTip("全机共享上限，修改数字可自定义。异常后连续正常盘点 5 分钟才逐步提速。")
                self.gear.currentIndexChanged.connect(self.choose_rate)
                self.live_rpm.valueChanged.connect(self.sync_rate)
                self.live_slots.valueChanged.connect(self.sync_rate)
                self.rate_path = DATA / "live-rate.txt"
                try:
                    previous = int(self.rate_path.read_text(encoding="ascii"))
                    if 1 <= previous <= live.MAX_RPM:
                        self.live_rpm.setValue(previous)
                except (OSError, ValueError):
                    pass
                self.live_limit = spin(0, 10000, 0)
                self.live_limit.setSpecialValueText("持续")
                for title, field in [
                    ("并发", self.live_slots),
                    ("档位", self.gear),
                    ("上限（件/分）", self.live_rpm),
                    ("件数", self.live_limit),
                ]:
                    label(l, title)
                    l.addWidget(field)
                btn(l, "检查配对", self.probe)
                l.addStretch()
            else:
                self.shop = combo(["CD1", "CD2"])
                l.addWidget(self.shop)
                self.count = spin(1, 10000, 50)
                label(l, "抽样件数")
                l.addWidget(self.count)
                label(
                    l,
                    "只读运营池快照，使用店铺配送窗口。确认样本后才访问商品页。",
                    "muted",
                )
                l.addStretch()
        self.mode.currentIndexChanged.connect(self.mode_changed)
        l = line(v)
        label(l, "批次")
        self.jobs = QComboBox()
        self.jobs.setMinimumWidth(352)
        l.addWidget(self.jobs)
        self.jobs.currentIndexChanged.connect(self.load_job)
        self.resume = btn(l, "续盘", self.resume_job)
        self.retry = btn(l, "重测异常", self.retry_job)
        l.addStretch()
        self.q = QLineEdit()
        self.q.setPlaceholderText("查找 ASIN 或原因")
        self.q.setMaximumWidth(195)
        l.addWidget(self.q)
        self.q.textChanged.connect(self.redraw)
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
            "就绪 · 选择模式后启动。双击盘点记录查看详情。",
            "muted",
        )
        self.status.setWordWrap(True)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("亚马逊盘点")
        menu = QMenu(self)
        menu.addAction("显示工作台", self.restore)
        menu.addAction("退出", self.close)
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
        ):
            QTimer.singleShot(0, lambda: self.hide() if self.isMinimized() else None)

    def choose_rate(self, index):
        rates = list(live.PRESETS.values())
        if 0 <= index < len(rates):
            self.live_rpm.setValue(rates[index])
        else:
            self.live_rpm.setFocus()
            self.live_rpm.selectAll()

    def sync_rate(self):
        rpm = self.live_rpm.value()
        rates = list(live.PRESETS.values())
        self.gear.blockSignals(True)
        self.gear.setCurrentIndex(rates.index(rpm) if rpm in rates else len(rates))
        self.gear.blockSignals(False)
        if self.mode.currentIndex() == 2:
            mode = "双页交错" if live.read_limit(rpm, self.live_slots.value()) == 2 else "轮流读页"
            self.conf.setText(f"{mode} · {live.start_rate(rpm)} 件/分起步 · 最短间隔 {60/rpm:.2f} 秒")

    def mode_changed(self):
        i = self.mode.currentIndex()
        self.stack.setCurrentIndex(i)
        self.badge.setText("正式队列 · 回传 CD" if i == 2 else "本地测试 · 不回传")
        if i == 2:
            self.startbtn.setText("启动正式盘点")
            self.sync_rate()
            return
        self.startbtn.setText("读取样本" if i else "开始盘点")
        self.conf.setText(
            f"新批次  {self.cfg['slots']} 路  ·  {self.cfg['rpm']} 页/分  ·  "
            + ("店铺时效" if i else f"{self.cfg['days']} 天配送")
        )

    def options(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("运行设置")
        f = QFormLayout(dlg)
        w = {}
        for k, name, lo, hi in [
            ("slots", "并发上限", 1, 8),
            ("rpm", "本程序每分钟最多打开商品页", 1, 60),
            ("days", "手动测试配送天数", 1, 60),
            ("recycle", "测试模式每个页签处理件数", 5, 250),
        ]:
            w[k] = spin(lo, hi, self.cfg[k])
            f.addRow(name, w[k])
        f.addRow(
            QLabel(
                "使用有窗口 Chrome，正常加载图片。正式盘点每件单独打开页签，回传后关闭。"
            )
        )
        startup = QCheckBox("开机登录后启动到托盘，不自动开始盘点")
        startup.setChecked(autostart())
        f.addRow(startup)
        f.addRow(QLabel("新设置应用于新批次。续盘沿用原批次参数。"))
        actions = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        actions.button(QDialogButtonBox.Save).setText("保存")
        actions.button(QDialogButtonBox.Cancel).setText("取消")
        actions.accepted.connect(dlg.accept)
        actions.rejected.connect(dlg.reject)
        f.addRow(actions)
        if dlg.exec():
            if startup.isChecked() != autostart():
                autostart(startup.isChecked())
            self.cfg = dict({k: b.value() for k, b in w.items()}, light=False)
            tmp = self.settings.with_suffix(".tmp")
            tmp.write_text(store.dump(self.cfg), "utf8")
            tmp.replace(self.settings)
            self.mode_changed()
            if not self.j:
                self.load_job()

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

    def reload(self):
        self.jobs.blockSignals(True)
        self.jobs.clear()
        for j, ts, name in self.db.jobs():
            self.jobs.addItem(f"#{j}   {ts}   {name}", j)
        self.jobs.blockSignals(False)
        self.load_job()

    def load_job(self):
        self.j = self.jobs.currentData()
        self.rows = {a: (b, r) for a, b, r in self.db.rows(self.j)}
        self.done = sum(r is not None for b, r in self.rows.values())
        self.errors = sum(
            r is not None and r["result"] == "error" for b, r in self.rows.values()
        )
        self.warn = sum(self.warning(r) for b, r in self.rows.values() if r)
        self.parameters = self.db.config(self.j) if self.j else self.cfg
        self.slotsview.setRowCount(self.parameters["slots"])
        self.slots = {}
        self.last = {}
        self.started = 0
        self.session = 0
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
                "CD 回传" if self.parameters.get("live") else "对照"
            )
        self.tabs.setTabEnabled(3, not self.parameters.get("live"))
        self.q.clear()
        self.redraw()
        self.buttons()
        self.numbers()

    def buttons(self):
        for w in [self.mode, self.stack, self.settingsbtn, self.startbtn, self.jobs, self.environment]:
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
        diag.exec()

    def redraw(self):
        idx = self.tabs.currentIndex()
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
        label(layout, "独立 Chrome  ·  Amazon.fr  ·  93120", "brand")
        label(layout, "卖家精灵  ·  " + lab.seller_status(), "badge")
        label(layout, "独立保存配送地区和扩展。请勿在盘点环境中登录个人账号。")
        label(layout, "检查地区只访问首页。安装扩展需在 Chrome 中确认，完成后关闭浏览器。")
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
        self.status.setText("正在检查地区…" if action == 1 else "请在盘点 Chrome 中操作，完成后关闭该窗口")

        def work():
            try:
                msg = asyncio.run(lab.manage_environment(action))
            except Exception as exc:
                msg = "环境检查未完成 · " + runner.short(exc)
            msg += " · 卖家精灵" + lab.seller_status()
            try:
                with (DATA / "chrome-check.log").open("a", encoding="utf8") as f:
                    print(now(), msg, file=f)
            finally:
                self.stream.put(("end", msg))

        self.thread = threading.Thread(target=work)
        self.thread.start()

    def probe(self):
        shop = self.live_shop.currentText()
        self.busy = True
        self.buttons()
        self.status.setText("验证设备 · 不领取任务")

        def verify():
            try:
                c = live.Client(shop)
                m = c.probe()
                msg = f"{shop} 已配对 · {live.NAME} · {c.device[:8].upper()} · 配送 {m['deliveryDays']} 天"
            except Exception as exc:
                msg = runner.short(exc)
            self.stream.put(("end", msg))

        threading.Thread(target=verify, daemon=True).start()

    def begin(self):
        if self.mode.currentIndex() == 2:
            shop = self.live_shop.currentText()
            cfg = dict(
                self.cfg, slots=self.live_slots.value(), rpm=self.live_rpm.value()
            )
            limit = self.live_limit.value()
            qty = f"最多 {limit} 件" if limit else "持续领取"
            if (
                QMessageBox.question(
                    self,
                    "确认正式盘点",
                    f"{shop} · {cfg['slots']} 路 · {live.start_rate(cfg['rpm'])} 起步，上限 {cfg['rpm']} 件/分 · {qty}\n将领取真实任务并回传 CD，可能触发改价、补货、清零或下架。",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                == QMessageBox.Yes
            ):
                live.create(self.db, shop, cfg, limit)
                try:
                    self.rate_path.write_text(str(cfg["rpm"]), encoding="ascii")
                except OSError:
                    self.logbox.appendPlainText("本次档位生效，但未能保存到下次启动")
                self.reload()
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
                self.stream.put(("end", "取样失败 · " + runner.short(e)))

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
            self.db.create(name, cfg, items)
            self.reload()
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
        self.cooldown = None
        self.ctl = runner.Control()
        self.ctl.interactive = True
        self.busy = self.active = True
        self.started = time.monotonic()
        self.session = 0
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
        if self.ctl.pause.is_set():
            self.ctl.pause.clear()
            self.pausebtn.setText("暂停")
            self.status.setText("继续盘点")
        else:
            self.ctl.pause.set()
            self.pausebtn.setText("继续")
            self.status.setText("暂停新任务 · 已打开的商品处理完后等待")

    def stop(self):
        self.ctl.stop.set()
        self.buttons()
        self.status.setText("停止中 · 等待在途页面结束，进度逐件保存")

    def closeEvent(self, e):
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
        self.tray.hide()
        self.db.conn.close()
        e.accept()

    def numbers(self):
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
                f"{self.done:,} / {total:,}",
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
        if self.tabs.currentIndex() == 0:
            for i in range(self.slotsview.rowCount()):
                a, k, t = self.slots.get(i, ("", "等待" if self.active else "空闲", 0))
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
        if time.monotonic() - self.last_hw > 2:
            self.last_hw = time.monotonic()
            self.hw.setText(
                f"本机 CPU  {psutil.cpu_percent():.0f}%     内存  {psutil.virtual_memory().percent:.0f}%"
            )
        while not self.stream.empty():
            k, v = self.stream.get()
            if k == "snapshot":
                self.busy = False
                self.buttons()
                name, (items, days) = v
                self.confirm(name + " 对照", dict(self.cfg, days=days), items)
            elif k == "row":
                a, r = v
                b = self.rows.get(a, ({}, None))[0]
                self.rows[a] = (b, r)
                self.session += 1
                self.done += 1
                self.warn += self.warning(r)
                self.errors += r["result"] == "error"
                self.last[r["slot"] - 1] = (
                    r.get("asin", a)
                    + "   "
                    + r["label"]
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
                self.pausebtn.setText("继续")
                self.status.setText(v)
                if not self.isVisible() and self.tray.isVisible():
                    self.tray.showMessage("盘点已暂停", v)
            elif k == "cooldown":
                self.cooldown = v
            elif k == "status":
                if not self.ctl.stop.is_set() and not self.ctl.pause.is_set():
                    self.status.setText(v)
            elif k == "end":
                self.managing = False
                self.active = self.busy = False
                self.slots.clear()
                self.buttons()
                self.pausebtn.setText("暂停")
                self.status.setText(v)
                if not self.isVisible() and self.tray.isVisible():
                    self.tray.showMessage("亚马逊盘点", v)
                if self.closing:
                    QTimer.singleShot(0, self.close)
        if self.active and self.cooldown and not self.ctl.pause.is_set() and not self.ctl.stop.is_set():
            why, until = self.cooldown
            left = int(until - time.monotonic() + 0.999)
            if left > 0:
                self.status.setText(f"{why} · 全部通道暂缓领取 · 剩余 {left} 秒")
            else:
                self.cooldown = None
                self.status.setText("退避结束 · 等待 CD 派发任务")
        self.numbers()


def main():
    os.chdir(ROOT)
    DATA.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(icon())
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

    def show():
        if (DATA / "show").exists():
            (DATA / "show").unlink(missing_ok=True)
            win.restore()

    check = QTimer()
    check.timeout.connect(show)
    check.start(700)
    if "--tray" not in sys.argv or not win.tray.isVisible():
        win.restore()
    if sys.argv[1:] == ["--live-cd1"]:

        def launch_live():
            live.create(
                win.db,
                "CD1",
                dict(win.cfg, slots=win.live_slots.value(), rpm=min(6, win.live_rpm.value())),
                0,
            )
            win.reload()
            win.start()

        QTimer.singleShot(0, launch_live)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
