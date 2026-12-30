import asyncio, os, time, threading
from collections import deque
from playwright.async_api import Error as BrowserError
import lab
from store import History, ROOT, now


class PauseEvent(threading.Event):
    # A pause can begin and end between two successful reports.
    generation = 0

    def set(self):
        self.generation += 1
        super().set()


class Control:
    def __init__(self):
        self.stop = threading.Event()
        self.pause = PauseEvent()


class Pace:
    def __init__(self, rpm):
        if not 1 <= rpm <= 60:
            raise ValueError("访问频率超出范围")
        self.interval = 60 / rpm
        self.lock = asyncio.Lock()
        self.next = 0
        self.changed = asyncio.Event()

    def notify(self):
        self.changed.set()

    async def enter(self, ctl, ready=None, cancelled=None):
        async with self.lock:
            while not ctl.stop.is_set():
                if cancelled is not None and cancelled():
                    return False
                delay = self.next - time.monotonic()
                if not ctl.pause.is_set() and delay <= 0:
                    if ready is not None and not ready():
                        self.changed.clear()
                        try:
                            await asyncio.wait_for(self.changed.wait(), 0.2)
                        except TimeoutError:
                            pass
                        continue
                    self.next = time.monotonic() + self.interval
                    return True
                await asyncio.sleep(0.1 if ctl.pause.is_set() else min(0.1, delay))
        return False


def short(exc):
    return (str(exc).splitlines() or [type(exc).__name__])[0][:220]


async def batch(db, j, ctl, emit, ctx, pace, read=lab.one):
    cfg = db.config(j)
    pending = deque(a for a, b, r in db.rows(j) if r is None)
    protected = ""
    streak = 0

    def log(msg):
        db.log(j, msg)
        emit("log", msg)

    def protect(msg):
        nonlocal protected
        if not protected:
            protected = msg
            ctl.stop.set()
            log("保护暂停 · " + msg)

    async def worker(i):
        nonlocal streak
        page = None
        used = 0
        try:
            while pending and not ctl.stop.is_set():
                if page is None or page.is_closed() or used >= cfg["recycle"]:
                    if page and not page.is_closed():
                        await page.close()
                    page = await ctx.new_page()
                    used = 0
                emit("slot", (i, "", "等待"))
                if not await pace.enter(ctl) or not pending:
                    return
                a = pending.popleft()
                t = time.monotonic()
                used += 1
                emit("slot", (i, a, "读取中"))
                try:
                    r = await asyncio.wait_for(
                        read(page, a, cfg["days"], True), timeout=65
                    )
                    if r["asin"] != a:
                        raise lab.ItemIssue("结果与目标 ASIN 不一致")
                except lab.Halt as e:
                    protect(a + " · " + short(e))
                    return
                except (BrowserError, TimeoutError, lab.ItemIssue) as e:
                    if not ctx.browser.is_connected():
                        raise
                    msg = short(e)
                    if any(
                        k in msg
                        for k in (
                            "ERR_INTERNET_DISCONNECTED",
                            "ERR_NAME_NOT_RESOLVED",
                            "ERR_PROXY_CONNECTION_FAILED",
                            "ERR_CONNECTION_REFUSED",
                            "ERR_CERT_",
                        )
                    ):
                        protect(a + " · 网络不可用 · " + msg)
                        return
                    r = dict(asin=a, label="读取异常", result="error", note=msg)
                    used = cfg["recycle"]
                r.update(time=now(), sec=round(time.monotonic() - t, 2), slot=i + 1)
                warn = r["result"] == "error" or r["label"] == "待复核"
                if warn:
                    log(a + " · " + r["note"])
                # Explicit no-offer messages are business findings, not broken pages.
                known_empty = r["result"] == "empty" and r.get("note", "").startswith(
                    (
                        "缺项清零 · 无主报价 · 仅显示其他购买选项",
                        "缺项清零 · 未确认新品报价，已排除二手或订阅选项",
                    )
                )
                streak = streak + 1 if warn and not known_empty else 0
                db.record(j, a, r)
                emit("row", (a, r))
                if streak >= 3:
                    protect("连续 3 件异常或缺项，请检查页面后再继续")
        except Exception as e:
            if isinstance(e, BrowserError) and not ctx.browser.is_connected():
                raise
            protect("通道 " + str(i + 1) + " · " + short(e))
        finally:
            emit("slot", (i, "", "空闲"))
            if page and not page.is_closed():
                try:
                    await page.close()
                except BrowserError:
                    pass

    tasks = [
        asyncio.create_task(worker(i)) for i in range(min(cfg["slots"], len(pending)))
    ]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return protected


async def execute(j, ctl, emit, path=None):
    db = History(path)

    def log(msg):
        db.log(j, msg)
        emit("log", msg)

    try:
        tmp = ROOT / "runtime"
        tmp.mkdir(exist_ok=True)
        os.environ["TEMP"] = os.environ["TMP"] = str(tmp)
        cfg = db.config(j)
        if not (
            1 <= cfg["slots"] <= 8
            and 1 <= cfg["days"] <= 60
            and 5 <= cfg["recycle"] <= 250
        ):
            raise ValueError("无效批次设置")
        pace = Pace(cfg["rpm"])
        log(
            f"启动 · {cfg['slots']} 路 · 每分钟最多 {cfg['rpm']} 页 · {cfg['days']} 天 · 每页签处理 {cfg['recycle']} 件后重建"
        )
        async with lab.async_playwright() as pw:
            for attempt in range(2):
                ctx = None
                try:
                    if ctl.stop.is_set():
                        break
                    emit("status", "核对邮编 93120")
                    ctx = await lab.launch(pw, persistent=True)
                    first = ctx.pages[0] if ctx.pages else await ctx.new_page()
                    postal = await asyncio.wait_for(lab.locate(first), timeout=70)
                    await first.goto("about:blank")
                    log(f"邮编{postal} 93120 · 卖家精灵{lab.seller_status()}")
                    emit("status", "盘点中")
                    reason = await batch(db, j, ctl, emit, ctx, pace)
                    if reason:
                        return "保护暂停 · " + reason
                    break
                except BrowserError:
                    if (
                        attempt
                        or ctl.stop.is_set()
                        or ctx is None
                        or ctx.browser.is_connected()
                    ):
                        raise
                    log("浏览器意外退出，重建一次并接续未完成商品")
                finally:
                    if ctx and ctx.browser.is_connected():
                        try:
                            await asyncio.wait_for(ctx.close(), 10)
                        except (TimeoutError, BrowserError):
                            pass
        left = sum(r is None for a, b, r in db.rows(j))
        state = f"已停止 · 剩余 {left} 件可续盘" if left else "盘点完成"
        log(state)
        return state
    except Exception as e:
        msg = "已暂停 · " + short(e)
        log(msg)
        return msg
    finally:
        db.conn.close()
