"""Authenticated CD queue client. Local history never stores bearer tokens or leases."""

import copy
import asyncio, hashlib, json, os, re, secrets, socket, ssl, time, urllib.request, urllib.error
from pathlib import Path
import lab, runner, store, routes, worten

NAME = "Python-" + socket.gethostname()[:20] + "-FR"
PRESETS = {"稳速": 10, "标准": 15, "快速": 18, "高速": 22}
PRESET_SLOTS = (1, 2, 2, 3)
IDLE_DELAYS = (8, 15, 30)
PAUSED_DELAY = 45
MAX_RPM = max(PRESETS.values())
SLOW_PAGE = 8
STAGES = {
    "queue": "通道排队", "pace": "调度等待", "guardWait": "其中等前页初检",
    "prepare": "提前建空页", "claim": "领取往返", "tab": "领取后建页",
    "guard": "导航及初检", "overlap": "提前放行至复检", "read": "商品读取与判定", "report": "回传往返",
    "total": "领取至回传", "interval": "全机开页间隔",
}


def start_rate(limit):
    return min(limit, 4 if limit <= 6 else 8 if limit <= 10 else 12 if limit <= 15 else 16 if limit <= 20 else 20)


def read_limit(rate, slots):
    return min(slots, 3 if rate >= 20 else 2 if rate > 10 else 1)


def preset_slots(index, attributes=False):
    return PRESET_SLOTS[index]


def gear_index(rpm, slots, attributes=False):
    return next((i for i, pair in enumerate(zip(PRESETS.values(), PRESET_SLOTS))
                 if (pair[0], preset_slots(i, attributes)) == (rpm, slots)), len(PRESETS))


RECOVERY_SECONDS = 300
BACKOFF = (30, 60, 120, 300)
SERVICE_DELAYS = (5, 10, 20, 30, 60, 90)
REPORT_RETRIES = (2, 4, 8)
RESTART_DELAYS = (10, 30, 60)


class ReadHealth:
    """Count final outcomes, never the individual attempts of a retry."""
    def __init__(self):
        self.failures = []
        self.streak = 0

    def record(self, failed, now):
        if not failed:
            self.streak = 0
            return
        self.streak += 1
        self.failures = [t for t in self.failures if now - t < 300] + [now]
        if self.streak >= 5:
            return "stop"
        if self.streak >= 3:
            self.failures.clear()
            return "backoff"
        if len(self.failures) >= 3:
            self.failures.clear()
            return "reduce"


class AdaptiveRate:
    """One shared rate for all lanes. Only future claims are throttled."""

    def __init__(self, cfg, log):
        self.limit = min(MAX_RPM, cfg["rpm"])
        self.slots = cfg["slots"]
        self.rate = start_rate(self.limit)
        self.pace = runner.Pace(self.rate)
        self.log = log
        self.samples = []
        self.ready = time.monotonic() + 15
        self.recovering = False
        self.normal_since = self.last_success = None
        self.generation = 0
        self.faults = 0
        self.durations = []
        log(f"动态调速 · 起步 {self.rate} · 上限 {self.limit} 件/分 · {self.slots} 路")

    def change(self, value, why, now):
        old = self.rate
        self.rate = min(self.limit, max(1, value))
        if old == self.rate:
            return
        self.pace.interval = 60 / self.rate
        if self.rate < old:
            # Preserve any longer protection pause already in effect.
            self.pace.next = max(self.pace.next, now + self.pace.interval)
        self.log(f"动态调速 · {old} → {self.rate} 件/分 · {why}")

    def interrupt(self):
        self.generation += 1
        self.normal_since = self.last_success = None
        self.samples.clear()
        self.durations.clear()
        self.ready = time.monotonic() + 15

    def fault(self, why):
        now = time.monotonic()
        self.interrupt()
        self.recovering = True
        self.change(min(10, max(1, self.rate // 2)), why, now)
        self.faults += 1
        seconds = BACKOFF[min(self.faults, len(BACKOFF)) - 1]
        self.pace.next = max(self.pace.next, now + seconds)
        self.log(f"{why} · 暂缓新领取至少 {seconds} 秒 · 连续正常盘点 5 分钟才可提速")

    def idle(self):
        now = time.monotonic()
        self.interrupt()
        self.change(min(start_rate(self.limit), self.rate), "队列空闲或店铺限单", now)

    def success(self, seconds):
        now = time.monotonic()
        if self.recovering:
            if self.last_success is not None and now - self.last_success > self.pace.interval + 75:
                self.interrupt()
            if self.normal_since is None:
                self.normal_since = now
            self.last_success = now
            if now - self.normal_since >= RECOVERY_SECONDS:
                self.recovering = False
                self.faults = 0
                self.log("连续正常盘点已满 5 分钟 · 恢复逐步调速")
        self.durations = self.durations[-4:] + [seconds]
        if not self.recovering and len(self.durations) == 5 and sum(d >= 12 for d in self.durations) >= 3:
            self.interrupt()
            self.recovering = True
            self.change(max(1, self.rate * 3 // 4), "近 5 件至少 3 件耗时达到 12 秒", now)
            return
        self.samples.append(seconds)
        self.samples = self.samples[-12:]
        if len(self.samples) < 12 or now < self.ready:
            return
        mean = sum(self.samples) / len(self.samples)
        target = max(1, int(60 * read_limit(self.limit, self.slots) * 0.93 / max(mean, 0.1)))
        if self.recovering and target > self.rate * 0.85:
            return
        self.samples.clear()
        self.ready = now + 15
        if target <= self.rate * 0.85:
            self.change(target, f"近 12 件平均 {mean:.1f} 秒", now)
        elif target > self.rate:
            self.change(min(self.rate + 1, target), f"近 12 件平均 {mean:.1f} 秒", now)


class Pairing(Exception):
    pass


class PendingPair(Pairing):
    pass


class Busy(OSError):
    """CD explicitly rejected this operation before processing it."""


def connection_failed(exc):
    return isinstance(getattr(exc, "reason", exc), (ConnectionRefusedError, socket.gaierror))


def retryable(exc):
    return not isinstance(getattr(exc, "reason", exc), (ssl.SSLError, PermissionError))


class Conflict(Exception):
    pass


def protect(data, decode=False):
    import ctypes as c

    class Blob(c.Structure):
        _fields_ = [("size", c.c_uint32), ("data", c.c_void_p)]

    src = c.create_string_buffer(data)
    out = Blob()
    raw = Blob(len(data), c.cast(src, c.c_void_p))
    crypt = c.WinDLL("crypt32", use_last_error=True)
    api = crypt.CryptUnprotectData if decode else crypt.CryptProtectData
    if not api(c.byref(raw), None, None, None, None, 1, c.byref(out)):
        raise c.WinError(c.get_last_error())
    try:
        return c.string_at(out.data, out.size)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(out.data))


import enrichment


class Client:
    def __init__(self, shop):
        if shop not in ("CD1", "CD2", "WT3"):
            raise ValueError("请选择店铺")
        self.shop = shop
        folder = store.DATA
        folder.mkdir(parents=True, exist_ok=True)
        host = store.server_host()
        if not routes.PROFILE and (folder / "atlas-site.json").is_file():
            routes.PROFILE = routes.load()
        self.server = f"https://{host}:8794"
        self.center = f"https://{host}:8795"
        self.ctx = store.server_context()
        path = folder / f"{host}.dpapi"
        if not path.exists():
            try:
                protected = protect(secrets.token_hex(32).encode("ascii"))
                with path.open("xb") as f:
                    f.write(protected)
            except FileExistsError:
                pass
        self.secret = protect(path.read_bytes(), True).decode("ascii")
        if not re.fullmatch("[a-f0-9]{64}", self.secret):
            raise ValueError("本机配对凭据损坏")
        self.device = hashlib.sha256(self.secret.encode()).hexdigest()

    def call(self, op, body):
        if (op in ("claim","report") and self.shop=="WT3") or (op=="worten" and self.shop!="WT3"):
            raise ValueError("任务平台不匹配")
        if op not in ("claim", "report", "heartbeat", "pair", "site", "worten"):
            raise ValueError("接口错误")
        req = urllib.request.Request(
            (self.center + "/api/robot/" + op if op in ("heartbeat","pair","site","worten") else
             self.server + "/api/robot/" + ("attributes/" if body.get("purpose") == enrichment.PURPOSE else "") + op + "?shop=" + self.shop),
            json.dumps(body).encode(),
            {
                **({"X-Atlas-Site": "1"} if op == "heartbeat" and not routes.PROFILE else {}),
                "Authorization": "Bearer " + self.secret,
                "Content-Type": "application/json",
            },
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            store.NoRedirect(),
            routes.Handler(context=self.ctx),
        )
        try:
            with opener.open(req, timeout=5 if op == "heartbeat" else 40 if op=="worten" else 15) as res:
                result = json.load(res)
            if not isinstance(result, dict):
                raise ValueError("服务响应异常")
            if op in ("site","heartbeat","pair") and "site" in result:
                try:
                    site = result.pop("site")
                    if site != routes.PROFILE:
                        routes.save(site)
                except (ValueError, OSError):
                    pass  # A local profile write failure must not discard a command.
            return result
        except urllib.error.HTTPError as e:
            with e:
                if e.code == 403:
                    raise Pairing(
                        "配对码 "
                        + self.device[:8].upper()
                        + " · 请在星桥设备中心 → 设备配对中核对并允许"
                    ) from None
                if e.code == 409:
                    reason = json.loads(e.read(4096)).get("error", "任务冲突")
                    if reason in ("任务忙，请稍后重试", "后台正在处理其他申请"):
                        raise Busy(reason) from None
                    raise Conflict(reason) from None
                if e.code >= 500:
                    raise OSError("服务 HTTP " + str(e.code)) from None
                raise RuntimeError("服务 HTTP " + str(e.code)) from None

    def check_pairing(self):
        result = self.call("pair", {"worker": NAME})
        code = self.device[:8].upper()
        if result.get("code") != code or type(result.get("paired")) is not bool:
            raise ValueError("设备中心响应无效，请核对服务器")
        if not result["paired"]:
            raise PendingPair(f"配对码 {code} · 请在设备中心 → 设备配对中允许，通过后自动连接")
        return code

    def probe(self):
        data = self.call("claim", dict(worker=NAME, probe=True))
        if data.get("shop") != self.shop or data.get("task") is not None:
            raise ValueError("店铺核验失败")
        return data


def validate(t):
    if (
        not isinstance(t, dict)
        or t.get("site") != "amazon.fr"
        or not store.ASIN.fullmatch(str(t.get("asin", "")))
        or type(t.get("id")) != int
        or t["id"] <= 0
        or not re.fullmatch("[a-f0-9]{48}", str(t.get("lease", "")))
        or type(t.get("seconds")) != int
        or t["seconds"] < 30
        or type(t.get("deliveryDays")) != int
        or not 1 <= t["deliveryDays"] <= 60
    ):
        raise ValueError("正式任务格式异常，暂停领取")


async def report(client, t, r, deadline, on_retry=None):
    if isinstance(client, worten.Queue):
        return await client.report(t,r,deadline,on_retry)
    if r.get("asin") != t["asin"] or r.get("result") not in (
        "ok",
        "empty",
        "late",
        "error",
    ):
        raise ValueError("商品或判定无效")
    if not isinstance(client, enrichment.Queue) and r["result"] == "ok" and (r.get("shipper") != "Amazon" or not r.get("price")):
        raise ValueError("缺少合格报价依据")
    body = {
        k: r[k]
        for k in (
            "asin",
            "result",
            "price",
            "note",
            "title",
            "image",
            "shipper",
            "thirdParty",
            "referencePrice",
            "url",
            "observed",
            "pageMissing",
            "selectedAsin",
            "mediaAsin",
            "asinRedirect",
            "operatorIssue",
        )
        if k in r
    }
    body.update(id=t["id"], lease=t["lease"])
    if isinstance(client, enrichment.Queue):
        body = enrichment.payload(t, r)
    for attempt in range(len(REPORT_RETRIES) + 1):
        if time.monotonic() >= deadline:
            raise Conflict("已超过回传安全时间")
        try:
            reply = await asyncio.to_thread(client.call, "report", body)
            if isinstance(client, enrichment.Queue):
                return enrichment.receipt(reply, r)
            if reply.get("duplicate") is True:
                return "重复回执已确认"
            if reply.get("state") == "done":
                if r["result"] == "empty" and (r.get("pageMissing") or r.get("asinRedirect")):
                    return "已登记下架"
                return "已回传" + (" · 重采待确认" if reply.get("recheck") else "")
            if r["result"] == "error" and reply.get("state") in ("pending", "failed"):
                return "已退回队列" if reply["state"] == "pending" else "已记录失败"
            raise RuntimeError("回传结果未确认")
        except OSError as exc:
            if attempt == len(REPORT_RETRIES) or not retryable(exc):
                raise
            delay = REPORT_RETRIES[attempt]
            if time.monotonic() + delay + 15 >= deadline:
                raise Conflict("回传剩余时间不足，取消重试") from exc
            if on_retry:
                on_retry(f"回传失败 · {delay} 秒后重试 {attempt + 1}/{len(REPORT_RETRIES)}")
            await asyncio.sleep(delay)


def create(db, shop, cfg, limit=0):
    if shop not in ("CD1", "CD2", "WT3") or not 0 <= limit <= 10000:
        raise ValueError("参数错误")
    cfg = dict(cfg, light=False, live=True, shop=shop, limit=limit)
    with db.conn as c:
        return c.execute(
            "INSERT INTO job(created,name,cfg) VALUES(?,?,?)",
            (store.now(), shop + (" 补亚马逊属性" if cfg.get("attributes") else " 正式盘点"), store.dump(cfg)),
        ).lastrowid


async def pump(db, j, ctl, emit, ctx, client, read=lab.one, *, restart=None):
    cfg = db.config(j)
    attributes = bool(cfg.get("attributes"))
    wt = isinstance(client, worten.Queue)
    if attributes != (client.attributes if wt else isinstance(client, enrichment.Queue)):
        raise ValueError("任务类型与队列不匹配")
    gate = asyncio.Lock()
    # None means the new tab has not yet passed the first page guard.
    readers = {}
    outstanding = set()
    guard_memory = getattr(ctl, "guard_memory", None)

    def recovery_point():
        if guard_memory is not None:
            guard_memory[0] = int(not getattr(ctl, "auto_attempt", 0) and not outstanding and not cfg["limit"] and not speed.recovering
                                  and not speed.faults and not ctl.stop.is_set() and not ctl.pause.is_set())
    provisional = set()

    def disconnected():
        return hasattr(ctx, "browser") and not ctx.browser.is_connected()

    async def lost_browser(exc):
        if isinstance(exc, lab.Halt):
            return False
        # A page can receive TargetClosed before the browser disconnect event.
        if not disconnected() and "has been closed" in str(exc):
            await asyncio.sleep(0.5)
        return disconnected()

    def can_open():
        now = time.monotonic()
        return len(readers) < read_limit(speed.rate, cfg["slots"]) and all(
            stamp is not None and now - stamp < SLOW_PAGE for stamp in readers.values()
        )

    last_open = None

    async def open_product(i, page, asin, days, stages):
        nonlocal last_open
        opened = time.monotonic()
        if last_open is not None:
            stages["interval"] = opened - last_open
        last_open = opened
        pace.next = max(pace.next, opened + pace.interval)
        def early():
            if (provisional or speed.recovering or speed.rate < 20 or ctl.pause.is_set()
                    or ctl.stop.is_set() or disconnected()):
                return
            provisional.add(i)
            stages["guard"] = time.monotonic() - opened
            readers[i] = opened
            pace.notify()

        def ready():
            if i in provisional:
                provisional.discard(i)
                stages["overlap"] = time.monotonic() - opened - stages["guard"]
            else:
                stages["guard"] = time.monotonic() - opened
            readers[i] = opened
            pace.notify()
        try:
            if wt:
                return await client.read(page,asin,days,on_ready=ready)
            if attributes and read is lab.one:
                return await read(page, asin, days, True, on_ready=ready, attributes=True)
            if read is lab.one:
                if speed.rate >= 20 and cfg["slots"] >= 3 and not speed.recovering:
                    return await read(page, asin, days, True, on_ready=ready, on_early=early)
                return await read(page, asin, days, True, on_ready=ready)
            ready()
            return await read(page, asin, days, True)
        finally:
            provisional.discard(i)
            elapsed = time.monotonic() - opened
            if "guard" in stages:
                stages["read"] = elapsed - stages["guard"] - stages.get("overlap", 0)
            else:
                stages["guard"] = elapsed

    resuming = bool(getattr(ctl, "auto_attempt", 0))
    claimed = getattr(ctl, "claimed", 0) if resuming else 0
    done = getattr(ctl, "reported", 0) if resuming else 0
    network_streak = getattr(ctl, "network_streak", 0) if resuming else 0
    errors = consecutive_503 = claim_failures = 0
    service_gap = 0
    retrying_reports = set()
    health = ctl.health if resuming and hasattr(ctl, "health") else ReadHealth()
    ctl.health = health
    empty_polls = 0
    waiting = False
    drained = False
    halt = ""

    def log(s):
        db.log(j, s)
        emit("log", s)

    speed = ctl.adaptive if resuming and hasattr(ctl, "adaptive") else AdaptiveRate(cfg, log)
    ctl.adaptive = speed
    if resuming:
        speed.log = log
        speed.interrupt()
        if getattr(ctl, "amazon_trial", False):
            speed.recovering = True
            speed.change(min(6, speed.rate), "亚马逊连接恢复后单路试运行", time.monotonic())
            log(f"单路试运行 · {speed.rate} 件/分 · 连续正常 5 分钟后逐步提速")
        else:
            log("业务检查通过 · 保留原调速状态")
    pace = speed.pace
    pause_generation = ctl.pause.generation

    def stop(s):
        nonlocal halt
        if '连续两次 HTTP 503' not in s or not getattr(ctl, 'service_until', 0):
            ctl.unsafe_restart = True
        if guard_memory is not None:
            guard_memory[0] = 0
        ctl.stop.set()
        if not halt:
            halt = s
            emit("status", s)
            log(s)

    def service_stop(reason, prefix="业务连接保护"):
        nonlocal halt
        if halt or ctl.stop.is_set():
            if getattr(ctl, "service_until", 0) or getattr(ctl, "network_outage", False):
                ctl.queue_restart_at = time.monotonic() + (360 if wt or attributes else 150)
            return
        if guard_memory is not None:
            guard_memory[0] = 0
        ctl.queue_restart_at = time.monotonic() + (360 if wt or attributes else 150)
        halt = prefix + " · " + reason
        ctl.stop.set()
        log(halt)
        emit("status",halt)

    def network_stop(reason, *, reading=False):
        if not halt and not ctl.stop.is_set():
            ctl.network_outage = True
            ctl.amazon_trial = True
            if reading:
                ctl.read_failure = reason
                service_stop(reason, "读取保护")
            else:
                service_stop("亚马逊网络中断 · " + reason)
            ctl.queue_restart_at = max(service_gap, speed.pace.next, time.monotonic() + 60)

    def backoff(reason, *, reading=False):
        if guard_memory is not None:
            guard_memory[0] = 0
        speed.fault(reason)
        if speed.faults > len(BACKOFF):
            if reading or network_streak >= 5:
                network_stop(reason, reading=reading)
            else:
                stop("未恢复期间异常达到 5 次，停止领取并等待人工检查")
        else:
            emit("cooldown", (reason, pace.next))

    async def lane(i):
        nonlocal claimed, done, errors, consecutive_503, pause_generation, claim_failures, network_streak
        nonlocal empty_polls, waiting, drained, service_gap
        page = None
        async def close_tab(already_failed=False):
            nonlocal page
            blank, page = page, None
            if blank and not blank.is_closed() and not disconnected():
                try:
                    await asyncio.wait_for(blank.close(), 8)
                except Exception as exc:
                    if await lost_browser(exc) or blank.is_closed():
                        return
                    issue = lab.classify_page_error(exc)
                    if not isinstance(issue, lab.ItemIssue):
                        raise
                    log("标签页关闭异常 · " + runner.short(issue))
                    if not already_failed:
                        backoff("标签页关闭异常")

        try:
            while not ctl.stop.is_set():
                if disconnected():
                    return
                emit("slot", (i, "", "等待领取"))
                queued = time.monotonic()
                async with gate:
                    if service_gap or drained or (cfg["limit"] and claimed >= cfg["limit"]):
                        return
                    turn = time.monotonic()
                    stages = {"queue": turn - queued}
                    # Only the next lane may prepare a blank tab. Never prefetch
                    # CD work or navigate until both pacing and page guards pass.
                    if claimed and not waiting and speed.rate >= 20 and cfg["slots"] >= 3:
                        # Do not compete with the preceding page's initial burst.
                        while (1 < pace.next - time.monotonic() <= pace.interval + 0.1
                               and not ctl.stop.is_set() and not ctl.pause.is_set()
                               and not speed.recovering and not disconnected()):
                            await asyncio.sleep(0.05)
                    if (claimed and not waiting and speed.rate >= 20 and cfg["slots"] >= 3
                            and not speed.recovering and not ctl.pause.is_set()
                            and not ctl.stop.is_set() and not disconnected()
                            and 0 < pace.next - time.monotonic() <= 1):
                        try:
                            preparing = time.monotonic()
                            page = await asyncio.wait_for(ctx.new_page(), 20)
                            stages["prepare"] = time.monotonic() - preparing
                        except Exception as exc:
                            if await lost_browser(exc):
                                return
                            issue = lab.classify_page_error(exc)
                            if not isinstance(issue, lab.ItemIssue):
                                raise
                            log("空白页准备失败，尚未领取任务 · " + runner.short(issue))
                            backoff("空白页准备失败")
                            continue
                    blocked_at = None
                    def eligible():
                        nonlocal blocked_at
                        if None in readers.values() and blocked_at is None:
                            blocked_at = time.monotonic()
                        if blocked_at is not None and None not in readers.values():
                            stages["guardWait"] = time.monotonic() - blocked_at
                            blocked_at = None
                        return not retrying_reports and can_open()
                    if not await pace.enter(ctl, eligible, cancelled=disconnected):
                        await close_tab()
                        return
                    if disconnected():
                        return
                    started = time.monotonic()
                    stages["pace"] = started - turn
                    stages.setdefault("guardWait", 0)
                    if pause_generation != ctl.pause.generation:
                        pause_generation = ctl.pause.generation
                        speed.interrupt()
                    attempt_generation = speed.generation
                    outstanding.add(i)
                    if guard_memory is not None:
                        guard_memory[0] = 0
                    try:
                        ans = await asyncio.to_thread(
                            client.call,
                            "claim",
                            dict(worker=NAME, checksShipper="amazon-exact", parallelism=cfg["slots"]) if attributes else dict(
                                worker=NAME,
                                checksShipper="amazon-exact",
                                watchMode="持续盘点" if not cfg["limit"] else "跑完退出",
                            ),
                        )
                    except OSError as exc:
                        await close_tab()
                        if waiting:
                            emit("standby", None)
                            waiting = False
                            empty_polls = 0
                        if not retryable(exc):
                            stop("业务连接安全检查失败 · " + runner.short(exc))
                            return
                        claim_failures += 1
                        outstanding.discard(i)
                        # A CD claim without a response may have committed. There is
                        # no worker release API: wait out its lease plus a margin.
                        unknown = not (isinstance(exc, Busy) or connection_failed(exc))
                        grace = (330 if attributes else 150) if unknown and not wt else 0
                        service_gap = time.monotonic() + grace
                        log("领取中断，等待在途回传 · " + runner.short(exc))
                        return
                    claim_failures = 0
                    stages["claim"] = time.monotonic() - started
                    t = ans["task"]
                    if t is None:
                        await close_tab()
                        if cfg["limit"]:
                            drained = True
                            return
                        speed.idle()
                        if ans.get("paused"):
                            empty_polls = 0
                            reason, delay = "店铺限单", PAUSED_DELAY
                        else:
                            delay = IDLE_DELAYS[min(empty_polls, len(IDLE_DELAYS)-1)]
                            if wt and type(ans.get("retryAfterSec")) is int:
                                delay = max(delay,min(65,ans["retryAfterSec"]))
                            empty_polls += 1
                            reason = "队列空闲"
                        if not waiting:
                            log(reason + " · 自动待机，保留浏览器")
                        waiting = True
                        outstanding.discard(i)
                        if not ans.get("paused"):
                            recovery_point()
                        pace.next = max(pace.next, time.monotonic() + delay)
                        emit("standby", (reason, pace.next))
                        continue
                    if wt:
                        pass  # Separate WT3 task and lease validation in worten.Queue
                    elif attributes:
                        enrichment.validate(t, client.shop)
                        t = dict(t, seconds=300)
                    else:
                        validate(t)
                    if waiting:
                        waiting = False
                        empty_polls = 0
                        emit("standby", None)
                        emit("status", "已领取新任务 · 继续盘点")
                        log("已结束待机 · 继续盘点")
                    claimed += 1
                    ctl.claimed = claimed
                    readers[i] = None
                a = t["asin"]
                emit("slot", (i, a, "补属性中" if attributes else "盘点中"))
                emit(
                    "status", f"{client.shop} · 已领取 {claimed} 件 · 动态目标 {speed.rate} 件/分"
                )
                deadline = started + t["seconds"] - 4
                started_read = started
                retried_503 = handled_503 = network_failed = False
                attention = False
                try:
                    tab_start = time.monotonic()
                    if page is None or page.is_closed():
                        page = await asyncio.wait_for(ctx.new_page(), 20)
                    stages["tab"] = time.monotonic() - tab_start
                    transient_retried = False
                    while True:
                        try:
                            r = await asyncio.wait_for(
                                open_product(i, page, a, t["deliveryDays"], stages),
                                min(65, max(1, deadline - time.monotonic() - 15)),
                            )
                            if wt and r.get("_trace") and r.get("note")=="页面加载不完整" and not transient_retried and not retried_503:
                                raise lab.ItemIssue("商品页临时加载失败 · 页面不完整")
                            if (attempt_generation == speed.generation and r.get("asin") == a
                                    and r.get("result") in ("ok", "empty", "late")):
                                consecutive_503 = 0
                            break
                        except lab.ServiceUnavailable as exc:
                            consecutive_503 += 1
                            if consecutive_503 >= 2 or retried_503 or getattr(ctl, "amazon_trial", False):
                                handled_503 = True
                                ctl.service_until = max(getattr(ctl, "service_until", 0), pace.next,
                                                        time.monotonic() + max(300, exc.delay))
                                ctl.amazon_trial = True
                                raise lab.Halt("连续两次 HTTP 503 或试运行再遇 503，已停止访问") from exc
                            retried_503 = True
                            speed.interrupt()
                            speed.recovering = True
                            now = time.monotonic()
                            speed.change(min(10, max(1, speed.rate // 2)), "HTTP 503", now)
                            delay = max(30, exc.delay)
                            pace.next = max(pace.next, now + delay)
                            # Keep the lane reserved. No fresh claims may race the probe.
                            readers[i] = None
                            emit("cooldown", ("HTTP 503", pace.next))
                            log(f"{a} · HTTP 503 · 暂缓至少 {delay} 秒，优先重试原任务")
                            while True:
                                now = time.monotonic()
                                if (ctl.stop.is_set() or ctl.pause.is_set() or disconnected()
                                        or max(now, pace.next) >= deadline - 30):
                                    handled_503 = True
                                    raise lab.ItemIssue("HTTP 503 · 未重试，退回队列") from exc
                                if now >= pace.next:
                                    break
                                await asyncio.sleep(min(.2, pace.next - now))
                            attempt_generation = speed.generation
                            stages["firstAttempt"] = now - started
                            started_read = now
                            log(f"{a} · HTTP 503 后低速重试")
                        except (lab.ItemIssue, lab.PageError, TimeoutError) as raw:
                            exc = lab.classify_page_error(raw)
                            if not isinstance(exc, lab.ItemIssue):
                                raise exc
                            # Only explicit transient document failures. Never replay
                            # a challenge, uncertain identity, transport or CD error.
                            if retried_503 or transient_retried or not str(exc).startswith((
                                "商品页临时加载失败", "商品页未响应", "商品页无响应",
                                "页面打不开（网络或超时）","商品页网络加载失败","商品页加载或读取超时",
                                "商品页加载超时", "商品文档在初检期间发生变化",
                                "商品页跳转未完成",
                            )):
                                raise
                            if disconnected() or page.is_closed():
                                raise exc
                            transient_retried = True
                            readers.pop(i, None)
                            pace.notify()
                            def cancel_retry():
                                return (disconnected() or ctl.pause.is_set() or ctl.stop.is_set()
                                        or speed.generation != attempt_generation
                                        or pause_generation != ctl.pause.generation
                                        or time.monotonic() >= deadline - 30)
                            if cancel_retry():
                                raise
                            # Reserve another slot under the same rate and concurrency
                            # limits, with enough lease time left for one report.
                            pace.next = max(pace.next, time.monotonic() + 2)
                            try:
                                async with asyncio.timeout(min(15, deadline - time.monotonic() - 30)):
                                    async with gate:
                                        if not await pace.enter(ctl, can_open, cancelled=cancel_retry):
                                            raise exc
                                        readers[i] = None
                            except TimeoutError:
                                raise exc
                            log(f"{a} · {runner.short(exc)} · 原任务重试一次")
                            stages["firstAttempt"] = time.monotonic() - started
                            started_read = time.monotonic()
                    if r.get("asin") != a:
                        raise lab.ItemIssue("商品编号不匹配")
                except Exception as exc:
                    issue = lab.classify_page_error(exc)
                    network_failed = network_error(issue)
                    reason = runner.short(issue)
                    if await lost_browser(exc):
                        reason = "Chrome 断开，未完成读取，交由业务系统安排重试"
                    elif isinstance(issue, (lab.ItemIssue, lab.TransportFailure)):
                        log(f"{a} · {reason} · 按读取异常回传，交由业务系统安排重试")
                    elif (
                        isinstance(exc, lab.Halt)
                        and getattr(ctl, "interactive", False)
                        and any(word in reason for word in ("登录", "验证页", "邮编"))
                        and page
                        and not page.is_closed()
                    ):
                        ctl.unsafe_restart = True
                        attention = True
                        ctl.pause.set()
                        emit(
                            "attention",
                            a
                            + " · "
                            + reason
                            + "。请检查 Chrome 页面，处理后点继续，或停止。",
                        )
                    else:
                        stop("保护暂停 · " + a + " · " + reason)
                    r = dict(
                        asin=a,
                        result="error",
                        label="读取异常",
                        operatorIssue=not isinstance(issue, lab.ItemIssue),
                        note="Python 读取异常 · " + reason,
                    )
                read_failed = r["result"] == "error"
                network_streak = network_streak + 1 if network_failed else 0
                ctl.network_streak = network_streak
                if read_failed:
                    ctl.healthy_since = None
                    if not r.get("operatorIssue"):
                        cause = str(r.get("note") or "商品页读取失败").removeprefix("Python 读取异常 · ")
                        category = "网络" if network_failed else "页面读取"
                        r["readDiagnostic"] = f"{category} · {cause[:150]}"
                if not handled_503:
                    if read_failed and r.get("operatorIssue"):
                        if not ctl.stop.is_set():
                            backoff("浏览器或连接异常")
                    else:
                        now = time.monotonic()
                        action = health.record(read_failed, now)
                        if action in ("stop", "backoff"):
                            reason = f"连续 {health.streak} 件读取异常 · {a} · {r['readDiagnostic']}"
                            if action == "stop":
                                if network_streak >= 5:
                                    network_stop("连续商品页加载失败 · " + reason)
                                else:
                                    network_stop(reason, reading=True)
                            else:
                                backoff(reason, reading=True)
                        elif action == "reduce":
                            speed.interrupt()
                            speed.recovering = True
                            speed.change(max(1, speed.rate * 3 // 4), "5 分钟内 3 件读取异常", now)
                        elif read_failed:
                            speed.normal_since = None
                            log(f"{a} · 单件读取失败，不调整整机速度")
                r["outcome"] = "read" if read_failed else "business" if r["result"] != "ok" else "ok"
                opened = readers.pop(i, None)
                pace.notify()
                if speed.rate <= 10 or (opened is not None and time.monotonic() - opened >= SLOW_PAGE):
                    pace.next = max(pace.next, time.monotonic() + min(3, pace.interval / 4))
                emit("slot", (i, a, "回传中"))
                report_start = time.monotonic()
                try:
                    def report_wait(reason):
                        retrying_reports.add(i)
                        log(f"{a} · {reason} · 暂缓新领取")
                        emit("status",reason)
                    ack = await report(client, t, r, deadline, report_wait)
                except Conflict as e:
                    log("回传冲突，保留原盘点速度")
                    ack = "未写入 · " + runner.short(e)
                    r = dict(r, result="error", outcome="report", label="回传冲突")
                    errors += 1
                    if errors >= 3:
                        stop("连续回传冲突，已停止领取")
                except Exception as e:
                    ack = "未确认 · " + runner.short(e)
                    r = dict(r, result="error", outcome="report", label="回传异常")
                    if isinstance(e, OSError) and retryable(e):
                        service_stop(ack)
                    else:
                        stop(ack)
                else:
                    errors = 0
                    if r["outcome"] == "ok" and r["result"] != "ok":
                        r["outcome"] = "business"
                    if (r["outcome"] in ("ok","business")
                            and attempt_generation == speed.generation
                            and not ctl.pause.is_set() and pause_generation == ctl.pause.generation):
                        speed.success(report_start - started_read)
                        if getattr(ctl, "auto_attempt", 0) and not ctl.stop.is_set():
                            confirm_recovery(ctl, speed, time.monotonic(), log)
                finally:
                    retrying_reports.discard(i)
                    pace.notify()
                finished = time.monotonic()
                stages["report"] = finished - report_start
                stages["total"] = finished - started
                r = {k: v for k, v in r.items() if k not in ("lease", "id", "_detail", "_trace")}
                r.update(
                    stages={k: round(v, 3) for k, v in stages.items()},
                    slot=i + 1,
                    time=store.now(),
                    days=t["deliveryDays"],
                    sec=round(stages["total"], 2),
                    ack=ack,
                    task=t["id"],
                    note=f"#{t['id']} · {ack} · {r.get('readPath', '读取异常')} · "
                    + (r["addressCheck"] + "，已重新核验 · " if r.get("addressCheck") else "")
                    + r.get("note", ""),
                )
                key = f"{a}#{t['id']}"
                with db.conn as c:
                    c.execute(
                        "INSERT OR REPLACE INTO item VALUES(?,?,?,?)",
                        (j, key, "{}", store.dump(r)),
                    )
                done += int(r["result"] != "error")
                ctl.reported = done
                emit("row", (key, r))
                outstanding.discard(i)
                if r["result"] != "error":
                    recovery_point()
                while attention and ctl.pause.is_set() and not ctl.stop.is_set():
                    if not ctx.browser.is_connected():
                        stop("Chrome 已关闭")
                        break
                    await asyncio.sleep(0.2)
                await close_tab(already_failed=r["result"] == "error")
                if ack == "已登记下架":
                    log(f"{a} · {r['label']} · {ack} · {r['note']}")
                elif r["result"] == "error" or "重采" in ack:
                    log(a + " " + r["note"])
        except Exception as exc:
            stop("正式盘点暂停 · " + runner.short(exc))
        finally:
            readers.pop(i, None)
            emit("slot", (i, "", "空闲"))

    # Drain every lane before replacing the shared session. Keep the same
    # batch, rate controller, protection counters and remaining claim budget.
    attempts = 0
    while True:
        before = done
        await asyncio.gather(
            *(lane(i) for i in range(min(cfg["slots"], cfg["limit"] or cfg["slots"])))
        )
        if service_gap and not ctl.stop.is_set():
            # All leases with a known id have finished their report path.
            # Never release a worker while a sibling lane may still be reading.
            recovered = False
            for delay in SERVICE_DELAYS:
                until = max(service_gap, time.monotonic() + delay)
                notice = f"业务服务中断 · {max(1,round(until-time.monotonic()))} 秒后核对任务 · 保留盘点速度"
                log(notice)
                emit("status", notice)
                emit("cooldown", (notice, until))
                while not ctl.stop.is_set() and (ctl.pause.is_set() or time.monotonic() < until):
                    await asyncio.sleep(.2)
                if ctl.stop.is_set():
                    break
                try:
                    await asyncio.to_thread(client.probe)
                    if wt:
                        count = await asyncio.to_thread(client.reconcile)
                        log(f"Worten 已核对旧批次 · 退回 {count} 件未完成任务")
                    recovered = True
                    break
                except OSError as exc:
                    if retryable(exc):
                        log("业务连接仍不可用 · "+runner.short(exc))
                        continue
                    stop("业务连接安全检查失败")
                    break
                except Exception as exc:
                    stop("任务核对未通过 · "+runner.short(exc))
                    break
            emit("cooldown", None)
            if ctl.stop.is_set():
                break
            if not recovered or claim_failures >= 5:
                service_stop("业务服务反复异常，请检查服务后重启")
                break
            service_gap = 0
            emit("status","业务连接和任务已核对，继续原批次")
            if not disconnected():
                continue
        if (ctl.stop.is_set() or drained or (cfg["limit"] and claimed >= cfg["limit"])
                or not disconnected()):
            break
        if restart is None:
            stop("Chrome 已关闭，已停止领取")
            break
        if done > before:
            attempts = 0
        waiting = False
        emit("standby", None)
        speed.idle()
        log(f"Chrome 连接断开 · 已领取 {claimed} 件 · 有效回传 {done} 件")
        while not ctl.stop.is_set():
            if attempts >= len(RESTART_DELAYS):
                stop("Chrome 连续 3 次未恢复有效盘点，已停止领取，请检查盘点环境")
                break
            pace.next = max(pace.next, time.monotonic() + RESTART_DELAYS[attempts])
            attempts += 1
            notice = f"Chrome 已断开 · 等待自动恢复 {attempts}/3"
            log(notice)
            emit("cooldown", (notice, pace.next))
            while not ctl.stop.is_set() and (ctl.pause.is_set() or time.monotonic() < pace.next):
                await asyncio.sleep(0.1)
            emit("cooldown", None)
            if ctl.stop.is_set():
                break
            emit("status", f"正在恢复 Chrome {attempts}/3 · 检查业务连接和地区")
            try:
                ctx = await restart()
                if ctl.stop.is_set():
                    break
                if disconnected():
                    raise ConnectionError("Chrome 再次断开")
            except Exception as exc:
                if isinstance(exc, lab.TransportFailure):
                    network_stop(str(exc))
                    break
                if (isinstance(exc, (Pairing, Conflict, ValueError, RuntimeError))
                        or isinstance(exc, lab.Halt) and not isinstance(exc, lab.TransportFailure)
                        or not retryable(exc)):
                    stop("恢复保护暂停 · " + runner.short(exc))
                    break
                log(f"恢复失败 {attempts}/3 · " + runner.short(exc))
                continue
            log("Chrome 已恢复 · 业务连接和地区核验通过 · 继续原批次")
            emit("status", "Chrome 已恢复 · 等待领取")
            break
        if ctl.stop.is_set():
            break
    if halt and service_gap:
        ctl.queue_restart_at = max(getattr(ctl, "queue_restart_at", 0), service_gap)
    return (
        halt or ("已停止" if ctl.stop.is_set() else "本轮结束")
    ) + f" · 领取 {claimed} 件 · 有效回传 {done} 件"


AUTO_ATTEMPTS = 3


def network_error(issue):
    if isinstance(issue, lab.TransportFailure):
        return True
    if not isinstance(issue, lab.ItemIssue):
        return False
    if issue.__cause__ is not None:
        cause = lab.classify_page_error(issue.__cause__)
        if isinstance(cause, lab.Halt):
            return False
        if "net::" in str(issue.__cause__):
            issue = cause
    return (str(issue).startswith(("商品页未响应", "商品页无响应", "商品页加载超时",
                                   "商品页加载或读取超时", "页面打不开（网络或超时）"))
            or bool(re.fullmatch(r"商品页网络加载失败 · ERR_(?:INTERNET_DISCONNECTED|"
                                 r"CONNECTION_(?:CLOSED|RESET|ABORTED|TIMED_OUT|FAILED)|"
                                 r"NAME_NOT_RESOLVED|NETWORK_CHANGED|TIMED_OUT|ADDRESS_UNREACHABLE|"
                                 r"EMPTY_RESPONSE|DNS_TIMED_OUT)", str(issue)))
            or bool(re.fullmatch(r"(?:商品页临时加载失败 · )?HTTP (?:408|500|502|504)(?: · 页面加载不完整)?", str(issue))))


class DrainStop:
    """End one browser session without consuming a concurrent operator stop."""
    def __init__(self, operator):
        self.operator = operator
        self.draining = False

    def set(self):
        self.draining = True

    def is_set(self):
        return self.draining or self.operator.is_set()

    def wait(self, seconds):
        return self.draining or self.operator.wait(seconds)


def confirm_recovery(ctl, speed, now, log):
    if (ctl.healthy_since is None or ctl.healthy_generation != speed.generation
            or now - ctl.last_good > speed.pace.interval + 75):
        ctl.healthy_since = now
        ctl.healthy_generation = speed.generation
    ctl.last_good = now
    if now - ctl.healthy_since >= RECOVERY_SECONDS:
        ctl.auto_attempt = 0
        ctl.amazon_trial = False
        log("连续正常回传 5 分钟 · 已恢复自动检查次数")


async def session(db, j, cfg, ctl, emit):
    client = Client(cfg["shop"])
    wt = cfg["shop"]=="WT3"
    if wt:
        client = worten.Queue(client, bool(cfg.get("attributes")))
    elif cfg.get("attributes"):
        client = enrichment.Queue(client)
    for attempt in range(4):
        while ctl.pause.is_set() and not ctl.stop.is_set():
            await asyncio.sleep(.25)
        if ctl.stop.is_set():
            return "已停止 · 已取消检查"
        try:
            await asyncio.to_thread(client.probe)
            break
        except OSError as exc:
            if not retryable(exc):
                raise
            if attempt == 3 or getattr(ctl, "auto_attempt", 0):
                ctl.queue_restart_at = time.monotonic() + 30
                return "业务连接保护 · 启动检查未通过，请检查服务后重启"
            delay = BACKOFF[attempt]
            notice = f"业务连接检查失败 · {delay} 秒后重试 {attempt+1}/3"
            db.log(j, notice)
            emit("status", notice)
            if await asyncio.to_thread(ctl.stop.wait, delay):
                return "已停止"
    tmp = store.ROOT / "runtime"
    tmp.mkdir(exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(tmp)
    async with lab.async_playwright() as pw:
        ctx = None

        async def open_session(recheck=True):
            nonlocal ctx
            if ctx is not None:
                if ctx.browser.is_connected():
                    await asyncio.wait_for(ctx.close(), 15)
                ctx = None
            if recheck:
                await asyncio.to_thread(client.probe)
                if ctl.stop.is_set():
                    return None
            ctx = await lab.launch(pw, persistent=True, **({"locale":"es-ES"} if wt else {}))
            if ctl.stop.is_set():
                return None
            first = ctx.pages[0] if ctx.pages else await ctx.new_page()
            try:
                postal = await asyncio.wait_for(worten.locate(first) if wt else lab.locate(first), 70)
            except (lab.PageError, lab.ItemIssue, lab.TransportFailure) as exc:
                issue = lab.classify_page_error(exc)
                if network_error(issue) and not isinstance(exc, lab.PageTimeout):
                    raise lab.TransportFailure("亚马逊首页网络连接失败") from exc
                raise issue
            await first.goto("about:blank")
            region = "Amazon.es · Portugal" if wt else "Amazon.fr · 93120"
            emit("log", f"盘点 Chrome · {region} {postal} · 卖家精灵{lab.seller_status()} · {NAME}")
            return ctx

        try:
            try:
                await open_session(recheck=False)
            except lab.TransportFailure as exc:
                ctl.network_outage = ctl.amazon_trial = True
                ctl.queue_restart_at = time.monotonic() + 60
                return "业务连接保护 · " + str(exc)
            if ctl.stop.is_set():
                return "已停止 · 已取消自动检查"
            msg = await pump(db, j, ctl, emit, ctx, client, restart=open_session)
        finally:
            try:
                if wt:
                    try:
                        await asyncio.to_thread(client.finish)
                    except OSError as exc:
                        # A lost release acknowledgement must not mask the original
                        # protection reason or permit restart before lease expiry.
                        if not retryable(exc) or not getattr(ctl, "queue_restart_at", 0):
                            raise
                        ctl.queue_restart_at = max(ctl.queue_restart_at, time.monotonic() + 360)
                        db.log(j,"释放未确认，等待业务系统回收旧批次")
            finally:
                if ctx is not None and ctx.browser.is_connected():
                    await ctx.close()
    return msg


async def supervise(db, j, cfg, ctl, emit):
    # Keep one batch, claim budget and adaptive controller across all attempts.
    cycle = copy.copy(ctl)
    cycle.auto_attempt = 0
    while True:
        cycle.stop = DrainStop(ctl.stop)
        cycle.healthy_since = None
        cycle.network_outage = False
        cycle.read_failure = ""
        cycle.service_until = cycle.queue_restart_at = 0
        try:
            msg = await session(db, j, cfg, cycle, emit)
        finally:
            ctl.claimed = getattr(cycle, "claimed", 0)
            ctl.unsafe_restart = getattr(cycle, "unsafe_restart", False)
            ctl.service_until = cycle.service_until
            ctl.queue_restart_at = cycle.queue_restart_at
        amazon = cycle.service_until and msg.startswith("保护暂停 · ")
        service = cycle.queue_restart_at and msg.startswith(("业务连接保护 · ", "读取保护 · "))
        if (ctl.unsafe_restart or not (amazon or service)
                or cfg["limit"] and ctl.claimed >= cfg["limit"]):
            return msg
        if ctl.stop.is_set():
            return "已停止 · 已取消自动检查"
        if cycle.auto_attempt >= AUTO_ATTEMPTS:
            return msg.replace(" · ", " · 自动恢复 3 次未稳定，请人工检查 · ", 1)
        if getattr(ctl, "guard_memory", None) is not None:
            ctl.guard_memory[0] = 0
        delay = (300 if amazon else 60 if cycle.network_outage else 30) * (2 ** cycle.auto_attempt)
        until = max(cycle.service_until, cycle.queue_restart_at, time.monotonic() + delay)
        cycle.auto_attempt += 1
        label = "亚马逊 503" if amazon else "亚马逊网络" if cycle.network_outage else "业务连接"
        if cycle.read_failure:
            label = "读取"
        notice = f"{label}保护 · 等待自动检查 {cycle.auto_attempt}/{AUTO_ATTEMPTS}"
        if cycle.network_outage:
            notice += " · " + msg.partition(" · ")[2].split(" · 领取 ")[0][:76]
        db.log(j, msg)
        db.log(j, notice)
        emit("log", notice)
        emit("standby", None)
        emit("cooldown", (notice, until))
        try:
            while not ctl.stop.is_set() and (ctl.pause.is_set() or time.monotonic() < until):
                await asyncio.sleep(.25)
        finally:
            emit("cooldown", None)
        if ctl.stop.is_set():
            return "已停止 · 已取消自动检查"
        emit("status", "自动检查 · 重新核验业务连接与配送地区")


async def execute(j, ctl, emit, path=None):
    db = store.History(path)
    try:
        cfg = db.config(j)
        if (
            not cfg.get("live")
            or not 1 <= cfg["slots"] <= 6
            or not 1 <= cfg["rpm"] <= MAX_RPM
        ):
            raise ValueError(f"正式盘点上限 6 路、{MAX_RPM} 件/分")
        msg = await supervise(db, j, cfg, ctl, emit)
    except Exception as e:
        msg = "未继续领取 · " + runner.short(e)
    finally:
        db.log(j, locals().get("msg", "盘点已结束"))
        db.conn.close()
    return msg
