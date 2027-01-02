import unittest, asyncio, time
from unittest.mock import patch, AsyncMock, MagicMock
import live, runner, store, lab
from test_desk import Ctx, cfg, fake


class Fake:
    shop = "CD1"

    def __init__(self):
        self.claimed = 0
        self.receipts = []

    def call(self, op, body):
        if op == "claim":
            assert body["checksShipper"] == "amazon-exact"
            self.claimed += 1
            return dict(
                task=dict(
                    site="amazon.fr",
                    id=self.claimed,
                    asin="B000000001",
                    lease=f"{self.claimed:048x}",
                    seconds=120,
                    deliveryDays=4,
                )
            )
        self.receipts.append(body)
        return {"state": "pending" if body["result"] == "error" else "done"}


class BrowserCtx(Ctx):
    def __init__(self, connected=True):
        super().__init__()
        self.browser = self
        self.connected = connected

    def is_connected(self):
        return self.connected


class RateTests(unittest.TestCase):
    def test_final_failures_in_window(self):
        h = live.ReadHealth()
        for t in (0, 160):
            self.assertIsNone(h.record(True,t))
            h.record(False,t+1)
        self.assertIsNone(h.record(True,301))
        h.record(False,302)
        self.assertEqual(h.record(True,303),"reduce")
        self.assertEqual(h.record(True,304),None)
        self.assertEqual(h.record(True,305),"backoff")
        self.assertEqual(h.record(True,306),"backoff")
        self.assertEqual(h.record(True,307),"stop")

    def setUp(self):
        clock = patch("live.time.monotonic", return_value=1000)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.speed = live.AdaptiveRate(dict(slots=6, rpm=6), lambda s: None)

    def window(self, seconds=4.95):
        self.clock.return_value += 16
        for _ in range(12):
            self.speed.success(seconds)
        return self.speed.rate

    def test_ramp_and_slow_pages(self):
        self.assertEqual(self.speed.rate, 4)
        self.assertEqual([self.window() for _ in range(7)], [5,6,6,6,6,6,6])
        self.assertEqual(self.window(40), 4)
        self.assertTrue(self.speed.recovering)
        self.assertEqual(self.window(40), 1)
        self.assertAlmostEqual(self.speed.pace.interval, 60 / 1)

    def test_preset_limits(self):
        for cap, start in [(6,4), (10,8), (15,12), (18,16), (20,16), (22,20), (2,2)]:
            self.speed = live.AdaptiveRate(dict(slots=2, rpm=cap), lambda s:None)
            self.assertEqual(self.speed.rate, start)
            for _ in range(6):
                self.window(3)
            self.assertEqual(self.speed.rate, cap)
            self.assertEqual(live.read_limit(cap, 1), 1)
            self.assertEqual(live.read_limit(cap, 6), 3 if cap >= 20 else 2 if cap > 10 else 1)
            self.speed.fault("模拟断网")
            self.assertEqual(live.read_limit(self.speed.rate, 6), 1)

    def test_backoff_steps_and_recovery(self):
        for delay in [30, 60, 120, 300]:
            self.speed.fault("网络故障")
            self.assertEqual(self.speed.pace.next, self.clock.return_value + delay)
            self.clock.return_value += delay
        for _ in range(6):
            self.speed.success(5)
            self.clock.return_value += 60
        self.assertFalse(self.speed.recovering)
        self.assertEqual(self.speed.faults, 0)

    def test_fault_and_recovery(self):
        self.window()
        self.speed.pace.next = 1316
        self.speed.fault("读取异常")
        self.assertEqual(self.speed.pace.next, 1316)
        self.assertEqual([self.window() for _ in range(19)], [2]*19)
        self.clock.return_value += 11
        self.speed.success(5)
        self.assertEqual(self.speed.rate, 2)
        self.clock.return_value += 1
        self.speed.success(5)
        self.assertEqual(self.speed.rate, 3)
        self.assertEqual(self.window(), 4)
        self.assertGreaterEqual(self.speed.pace.next, 1316)

    def test_waiting_and_interruptions_do_not_count(self):
        self.speed.fault("读取异常")
        self.clock.return_value += 600
        self.assertEqual(self.window(), 2)
        for reset in [self.speed.idle, self.speed.interrupt,
                      lambda: self.speed.fault("回传冲突")]:
            for _ in range(13):
                self.window()
            self.assertTrue(self.speed.recovering)
            reset()
            rate = self.speed.rate
            for _ in range(4):
                self.assertEqual(self.window(), rate)
            self.assertTrue(self.speed.recovering)
        self.clock.return_value += 600
        self.assertEqual(self.window(), 1)
        self.assertTrue(self.speed.recovering)

    def test_limits_and_idle(self):
        for _ in range(10):
            self.window(2)
        self.assertEqual(self.speed.rate, 6)
        self.speed.idle()
        self.assertEqual(self.speed.rate, 4)
        self.speed = live.AdaptiveRate(dict(slots=6, rpm=4), lambda s: None)
        self.speed.fault("异常")
        self.assertEqual(self.window(), 2)


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.c = Fake()
        self.db = store.History(":memory:")
        self.ctl = runner.Control()
        self.pace = runner.Pace(4)
        self.pace.interval = 0.001

    def tearDown(self):
        self.db.conn.close()

    async def recovery(self, ctx, restart, read=None, limit=2, emit=lambda *args: None):
        j = live.create(self.db, "CD1", dict(cfg, slots=3, rpm=22), limit)
        with (patch.object(runner, "Pace", return_value=self.pace),
              patch.object(live, "RESTART_DELAYS", (0, 0, 0)),
              patch.object(live, "BACKOFF", (0, 0, 0, 0))):
            return await asyncio.wait_for(live.pump(
                self.db, j, self.ctl, emit, ctx, self.c, read, restart=restart), 12)

    async def test_restart_after_report_keeps_budget(self):
        ctx = BrowserCtx()
        calls = []
        async def read(page, a, *args):
            ctx.connected = False
            return dict(fake(a), shipper="Amazon")
        async def restart():
            calls.append(len(self.c.receipts))
            return BrowserCtx()
        msg = await self.recovery(ctx, restart, read)
        self.assertEqual(calls, [1])
        self.assertIn("有效回传 2 件", msg)
        self.assertEqual([x["id"] for x in self.c.receipts], [1, 2])

    async def test_execute_rechecks_pairing_and_postal_before_claim(self):
        first, second = MagicMock(), MagicMock()
        for ctx in (first, second):
            ctx.pages = [AsyncMock()]
            ctx.close = AsyncMock()
        first.browser.is_connected.return_value = False
        second.browser.is_connected.return_value = True
        self.c.probe = MagicMock(side_effect=[{}, OSError("offline"), {}])
        self.c.call = MagicMock(return_value={"task": None})
        j = live.create(self.db, "CD1", dict(cfg, slots=3, rpm=22), 3)
        with (patch.object(live, "Client", return_value=self.c),
              patch.object(live, "RESTART_DELAYS", (0, 0, 0)),
              patch.object(lab, "async_playwright", return_value=MagicMock()),
              patch.object(lab, "seller_status", return_value="test"),
              patch.object(lab, "launch", side_effect=[first, second]) as launch,
              patch.object(lab, "locate", new=AsyncMock()) as locate,
              patch.object(store, "History", return_value=self.db),
              patch.dict(live.os.environ)):
            msg = await live.execute(j, self.ctl, lambda *args: None)
        self.assertIn("本轮结束", msg)
        self.assertEqual(self.c.probe.call_count, 3)
        self.assertEqual(launch.await_count, 2)
        self.assertEqual(locate.await_count, 2)
        self.c.call.assert_called_once()
        second.close.assert_awaited_once()

    async def test_midread_disconnect_reports_error_once(self):
        ctx = BrowserCtx()
        async def read(page, a, *args):
            if ctx.connected:
                ctx.connected = False
                raise ConnectionError("browser closed")
            return dict(fake(a), shipper="Amazon")
        async def restart():
            return BrowserCtx()
        await self.recovery(ctx, restart, read)
        self.assertEqual([x["result"] for x in self.c.receipts], ["error", "ok"])
        self.assertTrue(self.c.receipts[0]["operatorIssue"])

    async def test_restart_bound_and_guard(self):
        for error, count in [(OSError("offline"), 3), (lab.Halt("验证页"), 1),
                             (live.Pairing("重新配对"), 1), (lab.Halt("HTTP 429"), 1)]:
            self.ctl = runner.Control()
            calls = []
            async def restart():
                calls.append(True)
                raise error
            await self.recovery(BrowserCtx(False), restart)
            self.assertEqual(len(calls), count)
            self.assertTrue(self.ctl.stop.is_set())
            self.assertFalse(self.c.claimed)

    async def test_manual_stop_during_recovery(self):
        def emit(k, v):
            if k == "cooldown" and v:
                self.ctl.stop.set()
        calls = []
        async def restart():
            calls.append(True)
        await self.recovery(BrowserCtx(False), restart, emit=emit)
        self.assertFalse(calls)

    async def test_standby_disconnect_resumes_continuous_run(self):
        ctx = BrowserCtx()
        calls = []
        def claim(op, body):
            calls.append(op)
            if len(calls) == 1:
                ctx.connected = False
            else:
                self.ctl.stop.set()
            return dict(task=None)
        self.c.call = claim
        async def restart():
            calls.append("restart")
            return BrowserCtx()
        with patch.object(live, "IDLE_DELAYS", (0,)):
            await self.recovery(ctx, restart, limit=0)
        self.assertEqual(calls, ["claim", "restart", "claim"])

    async def test_all_lanes_disconnect_share_one_restart(self):
        ctx = BrowserCtx()
        ready = asyncio.Event()
        starts = []
        restarts = []
        async def read(page, a, *args):
            starts.append(a)
            if len(starts) == 3:
                ctx.connected = False
                ready.set()
            await ready.wait()
            return dict(fake(a), shipper="Amazon")
        async def restart():
            restarts.append(len(self.c.receipts))
            return BrowserCtx()
        await self.recovery(ctx, restart, read, limit=4)
        self.assertEqual(restarts, [3])
        self.assertEqual(len(self.c.receipts), 4)

    async def test_challenge_with_disconnect_does_not_restart(self):
        ctx = BrowserCtx()
        calls = []
        async def read(*args):
            ctx.connected = False
            raise lab.Halt("验证页")
        async def restart():
            calls.append(True)
        msg = await self.recovery(ctx, restart, read)
        self.assertIn("保护暂停", msg)
        self.assertFalse(calls)

    async def run_live(self, read, n=9, rpm=6, slots=6):
        j = live.create(self.db, "CD1", dict(cfg, slots=slots, rpm=rpm), n)
        with patch.object(runner, "Pace", return_value=self.pace):
            await live.pump(
                self.db, j, self.ctl, lambda *args: None, Ctx(), self.c, read
            )
        return self.db.rows(j)

    async def test_delayed_first_claim_cannot_bunch_navigations(self):
        self.pace.interval = 0.08
        starts = []
        call = self.c.call
        def slow(op, body):
            if op == "claim" and not self.c.claimed:
                time.sleep(0.15)
            return call(op, body)
        self.c.call = slow
        async def read(page, a, *args):
            starts.append(time.monotonic())
            return dict(fake(a), shipper="Amazon")
        await self.run_live(read, 4)
        self.assertEqual(len(starts), 4)
        self.assertTrue(all(b-a >= 0.079 for a,b in zip(starts, starts[1:])))

    async def test_shared(self):
        async def read(page, a, d, detail):
            assert d == 4
            await asyncio.sleep(0.025)
            return dict(
                fake(a),
                lease="offline",
                id=0,
                shipper="Amazon",
                title="Test",
                image="https://m.media-amazon.com/images/I/example.jpg",
            )

        rows = await self.run_live(read)
        self.assertEqual(len(rows), 9)
        self.assertTrue(
            all(
                x.get("title") == "Test" and x.get("image", "").endswith("example.jpg")
                for x in self.c.receipts
            )
        )
        self.assertEqual({r["id"] for r in self.c.receipts}, set(range(1, 10)))
        self.assertTrue(all(r["lease"] == f"{r['id']:048x}" for r in self.c.receipts))
        self.assertTrue(all("lease" not in r for a, b, r in rows))

    async def test_slow_read_holds_all_lanes(self):
        active = 0
        peak = 0
        async def read(page, a, *args):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.03)
            active -= 1
            return dict(fake(a), shipper="Amazon")
        rows = await self.run_live(read, 6)
        self.assertEqual((peak, len(rows)), (1, 6))
        self.assertGreater(len({r["slot"] for _, _, r in rows}), 1)

    async def test_high_gear_caps_overlapping_reads(self):
        peak = active = 0
        async def read(page, a, *args):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(.04)
            active -= 1
            return dict(fake(a), shipper="Amazon")
        self.assertEqual(len(await self.run_live(read, 6, rpm=20)), 6)
        self.assertEqual(peak, 2)
        peak = 0
        self.assertEqual(len(await self.run_live(read, 6, rpm=22)), 6)
        self.assertEqual(peak, 3)

    async def test_empty_queue_shared_standby(self):
        real = self.c.call
        states = iter(["empty"]*4 + ["work", "empty", "paused", "stop"])
        delays = []
        def call(op, body):
            if op == "report":
                return real(op, body)
            state = next(states)
            if state == "work":
                return real(op, body)
            if state == "stop":
                self.ctl.stop.set()
            return dict(task=None, paused=state == "paused")
        def emit(k, v):
            if k == "standby" and not self.ctl.stop.is_set():
                delays.append(round(v[1] - time.monotonic()) if v else None)
                self.pace.next = 0  # advance only the simulated idle timer
        async def read(page, a, *args):
            return dict(fake(a), shipper="Amazon")
        self.c.call = call
        j = live.create(self.db, "CD1", dict(cfg, slots=3, rpm=22), 0)
        with patch.object(runner, "Pace", return_value=self.pace):
            await asyncio.wait_for(live.pump(self.db, j, self.ctl, emit, Ctx(), self.c, read), 3)
        self.assertEqual(delays, [8,15,30,30,None,8,45])
        self.assertEqual(len(self.c.receipts), 1)

    async def test_fixed_limit_drains_once(self):
        with patch.object(self.c, "call", return_value={"task": None}) as call:
            self.assertEqual(await self.run_live(None, 10, rpm=22), [])
            call.assert_called_once()

    async def test_early_overlap_bounded_and_paced(self):
        starts = []
        self.pace.interval = .055
        second = asyncio.Event()
        async def guarded(page, a, *args, on_ready, on_early):
            starts.append(time.monotonic())
            n = len(starts)
            on_early()
            if n == 1:
                await asyncio.wait_for(second.wait(), 1)
                await asyncio.sleep(.09)
                self.assertEqual(len(starts), 2)
            if n == 2:
                second.set()
                await asyncio.sleep(.15)
            on_ready()
            return dict(fake(a), shipper="Amazon")
        with patch.object(lab, "one", guarded):
            rows = await self.run_live(guarded, 3, rpm=22)
        self.assertEqual(len(rows), 3)
        self.assertGreaterEqual(starts[1]-starts[0], .055)
        self.assertGreaterEqual(starts[2]-starts[1], .15)
        self.assertEqual(sum("overlap" in r["stages"] for _,_,r in rows), 2)

    async def test_high_gear_waits_for_initial_guard(self):
        async def guarded(page, a, *args, on_ready, on_early):
            await asyncio.sleep(.03)
            raise lab.Halt("HTTP 429")
        with patch.object(lab, "one", guarded):
            await self.run_live(guarded, 6, rpm=20)
        self.assertEqual(self.c.claimed, 1)
        self.assertTrue(self.ctl.stop.is_set())

    async def test_preparation_overlaps_only_blank_tab_and_preserves_spacing(self):
        starts = []
        self.pace.interval = .055
        async def guarded(page, a, *args, on_ready, on_early):
            starts.append(time.monotonic())
            await asyncio.sleep(.08)
            self.assertEqual(self.c.claimed, len(starts))
            on_ready()
            await asyncio.sleep(.015)
            return dict(fake(a), shipper="Amazon")
        with patch.object(lab, "one", guarded):
            rows = await self.run_live(guarded, 4, rpm=22)
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(b-a >= .08 for a,b in zip(starts, starts[1:])))
        stages = [r["stages"] for _,_,r in rows]
        self.assertNotIn("prepare", stages[0])
        self.assertTrue(any("prepare" in s for s in stages[1:]))
        self.assertTrue(any(s["guardWait"] > 0 for s in stages))
        for s in stages:
            self.assertGreaterEqual(s["guard"], .079)
            self.assertGreaterEqual(s["read"], .014)
            self.assertGreaterEqual(s["total"], s["read"] + s["guard"] - .002)
        self.assertFalse(any("stages" in body for body in self.c.receipts))

    async def test_high_gear_guard_stops_prepared_lane(self):
        self.pace.interval = .05
        async def guarded(page, a, *args, on_ready, on_early):
            await asyncio.sleep(.08)
            raise lab.Halt("HTTP 429")
        with patch.object(lab, "one", guarded):
            await self.run_live(guarded, 4, rpm=22)
        self.assertEqual(self.c.claimed, 1)
        self.assertTrue(self.ctl.stop.is_set())

    async def test_no_replay_after_unknown_claim(self):
        from unittest.mock import Mock
        self.c.call = Mock(side_effect=TimeoutError("timeout"))
        def emit(k,v):
            if k=="cooldown" and v:
                self.assertGreater(v[1],time.monotonic()+148)
                self.ctl.stop.set()
        j=live.create(self.db,"CD1",dict(cfg,slots=2,rpm=18),3)
        await asyncio.wait_for(live.pump(self.db,j,self.ctl,emit,Ctx(),self.c,None),2)
        self.assertEqual(self.c.call.call_count,1)

    async def test_transient_claim_does_not_burst(self):
        call = self.c.call
        self.c.call = MagicMock(side_effect=[live.Busy("忙"),call("claim",{"checksShipper":"amazon-exact"}),{"state":"done"}])
        self.c.probe=MagicMock()
        async def read(page,a,*args):
            return dict(fake(a),shipper="Amazon")
        with patch.object(live,'SERVICE_DELAYS',(.1,)):
            await asyncio.wait_for(self.run_live(read,1),2)
        self.c.probe.assert_called_once()
        self.assertEqual(self.c.call.call_count,3)
        self.assertEqual(self.pace.interval,.001)

    async def test_wt_server_restart_drains_before_release(self):
        import worten
        cli=MagicMock(shop="WT3")
        q=worten.Queue(cli,False)
        ops=[]
        old=q.run
        def send(endpoint,body):
            op=body['op']
            ops.append((op,body['run']))
            reply=dict(ok=True,shop="WT3")
            if op=="probe":
                return dict(reply,protocol=2,delivery_days=5,server_time="2027-01-01 12:00:00")
            if op=="claim":
                n=sum(k=='claim' for k,r in ops)
                if n==2: raise OSError("服务 HTTP 500")
                return dict(reply,task=dict(id=n,asin="B000000001",attempt=1))
            if op=="release":
                if sum(k=='release' for k,r in ops)==1:raise ConnectionResetError()
                return dict(reply,released=1)
            return dict(reply,result=dict(updated=1))
        cli.call.side_effect=send
        q.probe()
        async def read(page,a,days,on_ready):
            on_ready()
            await asyncio.sleep(.15)
            return dict(fake(a),_detail=dict(price=12,stock=1,delivery=1))
        q.read=read
        j=live.create(self.db,"WT3",dict(cfg,slots=2,rpm=18),2)
        with patch.object(runner,"Pace",return_value=self.pace),patch.object(live,'SERVICE_DELAYS',(0,0)):
            await asyncio.wait_for(live.pump(self.db,j,self.ctl,lambda *args:None,Ctx(),q),4)
        self.assertEqual([k for k,r in ops],["probe","claim","claim","report","probe","release","probe","release","claim","report"])
        self.assertTrue(all(r==old for k,r in ops[:-2]))
        self.assertNotEqual(old,q.run)
        self.assertFalse(q.pending or q.uncertain or self.ctl.stop.is_set())
        self.assertEqual(self.pace.interval,.001)

    async def test_queue_outage_is_recoverable(self):
        self.c.call=MagicMock(side_effect=ConnectionRefusedError())
        self.c.probe=MagicMock(side_effect=ConnectionRefusedError())
        with patch.object(live,'SERVICE_DELAYS',(0,0)):
            await self.run_live(None,2)
        self.assertTrue(self.ctl.stop.is_set())
        self.assertGreater(self.ctl.queue_restart_at,time.monotonic())
        self.assertFalse(getattr(self.ctl,'unsafe_restart',False))
        self.assertEqual(self.c.call.call_count,1)

    async def test_connection_error_never_reports_zero(self):
        async def read(*args):
            raise lab.TransportFailure("网络断开")
        await self.run_live(read, 1)
        self.assertEqual(self.c.receipts[0]["result"], "error")
        self.assertTrue(self.c.receipts[0]["operatorIssue"])
        self.assertFalse(self.ctl.stop.is_set())
        self.assertGreater(self.pace.next, time.monotonic() + 25)

    async def test_throttle_stops_all_lanes(self):
        async def read(*args):
            raise lab.Halt("HTTP 429，已停止访问")
        await self.run_live(read, 6)
        self.assertTrue(self.ctl.stop.is_set())
        self.assertEqual(self.c.claimed, 1)
        self.assertEqual(self.c.receipts[0]["result"], "error")

    async def test_one_bad_item_returns_only_that_task(self):
        async def read(page, a, *args):
            if self.c.claimed == 1:
                raise lab.ItemIssue("网址参数变化 · 未能稳定核验商品")
            return dict(fake(a), shipper="Amazon")
        with patch.object(live, "BACKOFF", (0, 0, 0, 0)):
            rows = await self.run_live(read, 2, rpm=1)
        self.assertFalse(self.ctl.stop.is_set())
        self.assertEqual([r["result"] for r in self.c.receipts], ["error", "ok"])
        first = self.c.receipts[0]
        self.assertFalse(first.get("operatorIssue"))
        self.assertFalse({"price", "pageMissing", "asinRedirect"} & first.keys())
        self.assertEqual(rows[0][2]["ack"], "已退回队列")

    async def test_one_transient_retry_same_lease(self):
        calls = []
        async def read(page, a, *args):
            calls.append(a)
            if len(calls) == 1:
                raise lab.ItemIssue("商品页临时加载失败 · HTTP 502")
            return dict(fake(a), shipper="Amazon")
        await self.run_live(read, 1)
        self.assertEqual(calls, ["B000000001"] * 2)
        self.assertEqual((self.c.claimed, len(self.c.receipts)), (1, 1))
        self.assertEqual(self.c.receipts[0]["result"], "ok")

    async def test_browser_error_policy(self):
        for reason in ("net::ERR_FAILED at https://www.amazon.fr/dp/B01DEFB65K?psc=1",
                       "net::ERR_EMPTY_RESPONSE", "net::ERR_UNEXPECTED_NEW_CODE",
                       "Page crashed", "Target page, context or browser has been closed"):
            self.assertIsInstance(lab.classify_page_error(lab.PageError(reason)), lab.ItemIssue)
        for code in ("ERR_CERT_DATE_INVALID", "ERR_SSL_PROTOCOL_ERROR", "ERR_PROXY_CONNECTION_FAILED",
                     "ERR_BLOCKED_BY_ADMINISTRATOR", "ERR_NETWORK_ACCESS_DENIED"):
            self.assertIsInstance(lab.classify_page_error(lab.PageError("net::"+code)), lab.Halt)
        bug = ValueError("unexpected parser error")
        self.assertIs(lab.classify_page_error(bug), bug)

    async def test_one_network_failure_no_global_cooldown(self):
        async def read(page, a, *args):
            if self.c.claimed == 1:
                raise lab.PageError("Page.goto: net::ERR_FAILED at https://www.amazon.fr/dp/B01DEFB65K?psc=1")
            return dict(fake(a), shipper="Amazon")
        interval = self.pace.interval
        rows = await asyncio.wait_for(self.run_live(read, 2, slots=1), 5)
        self.assertFalse(self.ctl.stop.is_set())
        self.assertEqual(self.pace.interval, interval)
        self.assertEqual(rows[0][2]["outcome"], "read")
        self.assertEqual([r["result"] for r in self.c.receipts], ["error", "ok"])
        failed = self.c.receipts[0]
        self.assertIn("ERR_FAILED", failed["note"])
        self.assertFalse(failed.get("operatorIssue"))
        self.assertFalse({"price","pageMissing","asinRedirect"} & failed.keys())

    async def test_persistent_faults_still_stop(self):
        pauses = []
        async def read(*args):
            raise lab.ItemIssue("页面未稳定")
        def emit(k, v):
            if k == "cooldown":
                pauses.append(round(v[1]-time.monotonic()))
            if k == "row":  # Skip the actual wait after all pacing adjustments.
                self.pace.next = 0
        j = live.create(self.db, "CD1", dict(cfg, slots=1, rpm=6), 10)
        with patch.object(runner, "Pace", return_value=self.pace):
            await asyncio.wait_for(live.pump(self.db, j, self.ctl, emit, Ctx(), self.c, read), 3)
        self.assertEqual(pauses, [30,60])
        self.assertTrue(self.ctl.stop.is_set())
        self.assertEqual(len(self.c.receipts), 5)

    async def test_mismatched_result_never_delists(self):
        async def read(page, a, *args):
            return dict(asin="B000000002", result="empty", pageMissing=True)
        await self.run_live(read, 1)
        self.assertFalse(self.ctl.stop.is_set())
        self.assertEqual(self.c.receipts[0]["result"], "error")
        self.assertNotIn("pageMissing", self.c.receipts[0])
        self.assertLess(self.pace.next, time.monotonic()+5)

    async def test_report_deadline_and_backoff(self):
        from unittest.mock import Mock, AsyncMock, call
        self.c.call = Mock(side_effect=[OSError(),OSError(),OSError(),dict(state="done")])
        t = dict(asin="B000000001", id=1, lease="d"*48)
        r = dict(fake(t["asin"]), shipper="Amazon")
        with patch("live.asyncio.sleep", new=AsyncMock()) as sleep:
            await live.report(self.c,t,r,time.monotonic()+100)
            self.assertEqual(sleep.await_args_list,[call(2),call(4),call(8)])
            self.c.call = Mock(side_effect=OSError())
            with self.assertRaises(live.Conflict):
                await live.report(self.c,t,r,time.monotonic()+10)
            self.assertEqual(self.c.call.call_count,1)

    async def test_block(self):
        async def read(*args):
            raise lab.Halt("登录页")

        await self.run_live(read, 1)
        self.assertTrue(self.ctl.stop.is_set())
        self.assertTrue(self.c.receipts[0]["operatorIssue"])
        self.assertEqual(self.c.receipts[0]["result"], "error")

    async def test_gaps_do_not_throttle_or_stop(self):
        async def read(page, a, *args):
            return dict(fake(a), result="empty", label="待复核", note="缺项清零 · 库存未获取")
        before = self.pace.interval
        await self.run_live(read, 4)
        self.assertFalse(self.ctl.stop.is_set())
        self.assertEqual(self.pace.interval, before)
        self.assertEqual([r["result"] for r in self.c.receipts], ["empty"] * 4)
        async def empty(page, a, *args):
            return dict(fake(a), result="empty", label="缺货", note="明确缺货")
        self.pace.next = 0
        self.pace.interval = 60 / 4
        await self.run_live(empty, 1)
        self.assertAlmostEqual(self.pace.interval, 60 / 4)

    async def test_503_retry_same_item_and_stop_only_on_repeat(self):
        calls = []
        async def read(page, asin, *args):
            calls.append(asin)
            if len(calls) != 2:
                raise lab.ServiceUnavailable()
            return dict(fake(asin), shipper="Amazon")
        delays = []
        j = live.create(self.db, "CD1", dict(cfg, slots=1, rpm=6), 5)
        def emit(kind, value):
            if kind == "cooldown":
                delays.append(round(value[1]-time.monotonic()))
            if kind in ("row", "cooldown"):
                self.pace.next = 0
        with patch.object(runner, "Pace", return_value=self.pace):
            msg = await asyncio.wait_for(live.pump(self.db,j,self.ctl,emit,Ctx(),self.c,read), 5)
        self.assertEqual(delays,[30,60])
        self.assertIn("连续两次 HTTP 503", msg)
        self.assertGreater(self.ctl.service_until, time.monotonic()+295)
        self.assertEqual(len(calls), 4)
        self.assertEqual(self.c.claimed, 2)
        self.assertEqual([r["result"] for r in self.c.receipts], ["ok","error"])

    async def test_two_lanes_503_stop_without_more_claims(self):
        barrier = asyncio.Barrier(2)
        async def read(*args):
            await barrier.wait()
            raise lab.ServiceUnavailable()
        msg = await self.recovery(BrowserCtx(), None, read, limit=6)
        self.assertIn("连续两次 HTTP 503", msg)
        self.assertEqual(self.c.claimed, 2)
        self.assertEqual([r["result"] for r in self.c.receipts],["error","error"])

    async def test_503_respects_long_retry_after(self):
        async def read(*args):
            raise lab.ServiceUnavailable(180)
        await self.run_live(read, 1)
        self.assertFalse(self.ctl.stop.is_set())
        self.assertGreater(self.pace.next, time.monotonic()+175)
        self.assertEqual(self.c.receipts[0]["result"], "error")

    async def test_report_retry_preserves_claim_rate(self):
        call = self.c.call
        failed = False
        def flaky(op, body):
            nonlocal failed
            if op == "report" and not failed:
                failed = True
                raise OSError("offline")
            return call(op, body)
        self.c.call = flaky
        async def read(page, a, *args):
            return dict(fake(a), shipper="Amazon")
        await self.run_live(read, 1)
        self.assertAlmostEqual(self.pace.interval, .001)
        self.assertEqual(len(self.c.receipts), 1)

    async def test_pause_keeps_page_until_operator_returns(self):
        async def read(*args):
            raise lab.Halt("登录页")

        self.ctl.interactive = True
        task = asyncio.create_task(self.run_live(read, 1))
        for _ in range(100):
            if self.c.receipts:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(self.ctl.pause.is_set())
        self.assertEqual(self.c.receipts[0]["result"], "error")
        self.ctl.pause.clear()
        self.assertEqual(len(await asyncio.wait_for(task, 2)), 1)

    async def test_paused(self):
        self.c.call = lambda *a: dict(task=None, paused=True)
        self.assertFalse(await self.run_live(None, 1))

    async def test_duplicate(self):
        t = dict(id=2, lease="d" * 48, asin="B000000001")
        self.c.call = lambda *a: dict(duplicate=True)
        r = dict(fake(t["asin"]), shipper="Amazon")
        self.assertIn("重复", await live.report(self.c, t, r, time.monotonic() + 50))
        with self.assertRaises(live.Conflict):
            await live.report(self.c, t, r, 0)
        with self.assertRaises(ValueError):
            await live.report(
                self.c, t, dict(r, shipper="Unknown"), time.monotonic() + 50
            )

    async def test_delist_receipt_and_continue(self):
        async def read(page, a, *args):
            if self.c.claimed == 1:
                return dict(asin=a, result="empty", label="商品页不存在", price=None,
                            note="法国站商品页不存在", observed=a, pageMissing=True, url=lab.BASE+"/dp/"+a)
            if self.c.claimed == 2:
                return dict(asin=a, result="empty", label="ASIN 跳转", price=None,
                            note="亚马逊 ASIN 跳转", observed="B000000002", asinRedirect=True,
                            url=lab.BASE+"/dp/B000000002")
            return dict(fake(a), shipper="Amazon")
        rows = await self.run_live(read, 3)
        self.assertEqual([r["ack"] for _,_,r in rows], ["已登记下架", "已登记下架", "已回传"])
        self.assertTrue(self.c.receipts[0]["pageMissing"])
        self.assertTrue(self.c.receipts[1]["asinRedirect"])
        self.assertFalse(self.ctl.stop.is_set())
        task = dict(id=4, asin="B000000001", lease="a"*48)
        self.c.call = lambda *a: dict(duplicate=True)
        self.assertNotIn("已登记下架", await live.report(self.c, task, rows[0][2], time.monotonic()+50))
        self.c.call = lambda *a: dict(state="failed")
        with self.assertRaises(RuntimeError):
            await live.report(self.c, task, rows[0][2], time.monotonic()+50)

    async def test_drain(self):
        async def read(page, a, *args):
            self.ctl.stop.set()
            return dict(fake(a), shipper="Amazon")

        rows = await self.run_live(read)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(self.c.receipts), 1)


class AutomaticRecovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctl = runner.Control()
        self.db = MagicMock()
        self.events = []
        self.clock = MagicMock(return_value=1000)
        self.waits = []
        self.emit = lambda k, v: self.events.append((k, v))

    async def simulate(self, session, limit=0):
        async def advance(_):
            until = self.events[-1][1][1]
            self.waits.append(until - self.clock())
            self.clock.return_value = until
        with (patch.object(live, "session", session),
              patch.object(live, "time", MagicMock(monotonic=self.clock)),
              patch.object(live.asyncio, "sleep", advance)):
            return await live.supervise(self.db, 5, dict(limit=limit,shop="CD1"), self.ctl, self.emit)

    async def test_backoff_ceiling(self):
        async def failed(db, j, cfg, c, emit):
            c.service_until = self.clock() + 310
            c.stop.set()
            return "保护暂停 · 连续两次 HTTP 503"
        self.assertIn("人工检查", await self.simulate(failed))
        self.assertEqual(self.waits, [310, 600, 1200])
        self.assertFalse(self.ctl.stop.is_set())

    async def test_queue_and_network(self):
        async def offline(db, j, cfg, c, emit):
            if c.auto_attempt == 2:
                self.assertEqual(c.claimed, 2)
                self.assertFalse(c.stop.is_set())
                return "完成"
            c.claimed = c.auto_attempt + 1
            c.network_outage = bool(c.auto_attempt)
            c.queue_restart_at = self.clock() + (60 if c.network_outage else 360)
            c.stop.set()
            return "业务连接保护 · 断开"
        self.assertEqual(await self.simulate(offline, 3), "完成")
        self.assertEqual(self.waits, [360, 120])
        self.assertEqual(self.ctl.claimed, 2)

    async def test_budget_unsafe_and_stop(self):
        async def offline(db, j, cfg, c, emit):
            c.claimed = 1
            c.queue_restart_at = self.clock() + 30
            c.stop.set()
            return "业务连接保护 · 断开"
        await self.simulate(offline, 1)
        self.ctl.unsafe_restart = True
        await self.simulate(offline)
        self.assertFalse(self.waits)
        self.ctl.unsafe_restart = False
        self.emit = lambda k, v: self.ctl.stop.set() if k == "cooldown" else None
        self.assertIn("已取消", await self.simulate(offline))
        self.assertFalse(self.waits)

    def test_network_whitelist(self):
        for code in ("CONNECTION_RESET", "INTERNET_DISCONNECTED", "NAME_NOT_RESOLVED", "NETWORK_CHANGED"):
            self.assertTrue(live.network_error(lab.classify_page_error(lab.PageError("net::ERR_"+code))))
        for code in ("CERT_DATE_INVALID", "BLOCKED_BY_CLIENT", "PROXY_CONNECTION_FAILED", "UNKNOWN"):
            self.assertFalse(live.network_error(lab.classify_page_error(lab.PageError("net::ERR_"+code))))
        for issue in (lab.Halt("登录"), lab.Halt("HTTP 429"), lab.ItemIssue("地址变化")):
            self.assertFalse(live.network_error(issue))

    def test_five_healthy_minutes(self):
        c = self.ctl
        c.auto_attempt, c.amazon_trial, c.healthy_since = 2, True, None
        speed = live.AdaptiveRate(dict(rpm=6,slots=2),self.db.log)
        for t in range(0,300,60):
            live.confirm_recovery(c,speed,t,self.db.log)
        self.assertEqual(c.auto_attempt,2)
        speed.interrupt()
        for t in range(300,600,60):
            live.confirm_recovery(c,speed,t,self.db.log)
        self.assertEqual(c.auto_attempt,2)
        live.confirm_recovery(c,speed,600,self.db.log)
        self.assertEqual(c.auto_attempt,0)
        self.assertFalse(c.amazon_trial)

    async def test_trial_keeps_budget_and_reprotects(self):
        c = self.ctl
        c.auto_attempt, c.amazon_trial, c.claimed = 1, True, 2
        db = store.History(":memory:")
        self.addCleanup(db.conn.close)
        j = live.create(db,"CD1",dict(cfg,slots=3,rpm=22),3)
        client = Fake()
        read = AsyncMock(side_effect=lab.ServiceUnavailable())
        with patch.object(runner.Pace, "enter", new=AsyncMock(return_value=True)):
            result = await asyncio.wait_for(live.pump(db,j,c,self.emit,Ctx(),client,read),4)
        self.assertIn("503",result)
        self.assertEqual((client.claimed, c.claimed, read.await_count), (1,3,1))
        self.assertTrue(c.adaptive.recovering)
        self.assertLessEqual(c.adaptive.rate,6)
        self.assertEqual(client.receipts[0]["result"], "error")

    async def test_network_streak(self):
        db = store.History(":memory:")
        self.addCleanup(db.conn.close)
        j = live.create(db,"CD1",dict(cfg,slots=1,rpm=18),9)
        client = Fake()
        pace = runner.Pace(6)
        pace.interval = .001
        def emit(k,v):
            if k in ("row","cooldown"):
                pace.next = 0
        read = AsyncMock(side_effect=lab.ItemIssue("商品页无响应"))
        with patch.object(pace,"enter",new=AsyncMock(return_value=True)), patch.object(runner,"Pace",return_value=pace):
            msg = await asyncio.wait_for(live.pump(db,j,self.ctl,emit,Ctx(),client,read),4)
        self.assertIn("网络中断",msg)
        self.assertEqual(client.claimed,5)
        self.assertTrue(self.ctl.network_outage)
        self.assertTrue(all(r["result"]=="error" for r in client.receipts))

    async def test_recheck_home_before_any_claim(self):
        client = MagicMock()
        ctx = MagicMock()
        ctx.close = AsyncMock()
        ctx.pages = [AsyncMock()]
        with (patch.object(live, "Client", return_value=client),
              patch.object(lab,"async_playwright",return_value=MagicMock()),
              patch.object(lab,"launch",new=AsyncMock(return_value=ctx)),
              patch.object(lab,"locate",new=AsyncMock(side_effect=[
                  lab.PageError("net::ERR_INTERNET_DISCONNECTED"),lab.Halt("验证页")])),
              patch.dict(live.os.environ)):
            with self.assertRaisesRegex(lab.Halt,"验证页"):
                await self.simulate(live.session)
        self.assertEqual(self.waits,[60])
        self.assertEqual(client.probe.call_count,2)
        self.assertEqual(ctx.close.await_count,2)
        client.call.assert_not_called()

    async def test_mixed_read_failures_then_trial_and_limit(self):
        db = store.History(":memory:")
        self.addCleanup(db.conn.close)
        j = live.create(db, "CD1", dict(cfg,slots=1,rpm=18),6)
        client = Fake()
        async def read(page,a,*args):
            if client.claimed < 6:
                raise lab.ItemIssue("页面未稳定" if client.claimed % 2 else "商品页网络加载失败 · ERR_CONNECTION_RESET")
            return dict(fake(a),shipper="Amazon")
        async def session(db,j,cfg,c,emit):
            return await live.pump(db,j,c,emit,Ctx(),client,read)
        def emit(k,v):
            if k == "cooldown" and v and "自动检查" in v[0]:
                self.events.append((k,v))
        async def advance(_):
            self.clock.return_value = self.events[-1][1][1]
        with (patch.object(live,"session",session),
              patch.object(runner.Pace,"enter",new=AsyncMock(return_value=True)),
              patch.object(live,"time",MagicMock(monotonic=self.clock)),
              patch.object(live.asyncio,"sleep",advance)):
            msg=await live.supervise(db,j,db.config(j),self.ctl,emit)
        self.assertEqual(client.claimed,6)
        self.assertIn("有效回传 1 件",msg)
        self.assertEqual(len(self.events),1)
        self.assertIn("页面未稳定",self.events[0][1][0])
        self.assertIn("B000000001",self.events[0][1][0])
        self.assertEqual([r["result"] for r in client.receipts],["error"]*5+["ok"])

    async def test_explicit_block_wins_over_read_streak(self):
        for reason in ("HTTP 429", "登录页", "证书异常", "验证码"):
            c=runner.Control()
            db=store.History(":memory:")
            self.addCleanup(db.conn.close)
            j=live.create(db,"CD1",dict(cfg,slots=1,rpm=18),8)
            client=Fake()
            async def read(*args):
                if client.claimed==5:
                    raise lab.Halt(reason)
                raise lab.ItemIssue("页面未稳定")
            with patch.object(runner.Pace,"enter",new=AsyncMock(return_value=True)):
                msg=await live.pump(db,j,c,self.emit,Ctx(),client,read)
            self.assertTrue(c.unsafe_restart)
            self.assertIn(reason,msg)
            self.assertFalse(getattr(c,"queue_restart_at",0))
