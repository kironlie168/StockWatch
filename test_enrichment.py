import unittest, asyncio
from unittest.mock import patch
import live, enrichment as e, store, runner
from test_live import BrowserCtx, cfg
from test_cd_rules import A, HTML, URL, DAY
from amazon_fr import parse_detail


class Gateway:
    shop = "CD2"
    def call(self, op, body):
        assert body["purpose"] == e.PURPOSE and body["shop"] == self.shop
        reply = dict(shop=self.shop, purpose=e.PURPOSE)
        if op == "claim" and not body.get("probe"):
            reply["task"] = dict(id="b"*32, asin=A, lease="a"*32, deliveryDays=5, shop=self.shop)
        if op == "report":
            self.body = body
            reply.update(reason="", dropped=False)
        return reply


class Attributes(unittest.IsolatedAsyncioTestCase):
    async def test_parallel(self):
        issued, received = [], []
        class Parallel(Gateway):
            def call(self, op, body):
                reply = super().call(op,body)
                if op == "claim":
                    assert body["parallelism"] == 3
                    issued.append("B%09d" % len(issued))
                    reply["task"].update(asin=issued[-1],lease="%032x" % len(issued))
                else:
                    received.append(body["asin"])
                return reply
        db = store.History(":memory:")
        self.addCleanup(db.conn.close)
        j = live.create(db, "CD2", dict(cfg, slots=3, attributes=True, rpm=22), 3)
        async def read(page, a, days, detail):
            while len(issued)<3:
                await asyncio.sleep(.01)
            await asyncio.sleep((2-issued.index(a))*.15)
            return dict(asin=a,observed=a,stock=True,delivery=True,price=10,shipper="Amazon",
                        title=a,image="img",result="ok",note="")
        pace=runner.Pace(22)
        pace.interval=.02
        with patch.object(runner,"Pace",return_value=pace):
            await asyncio.wait_for(live.pump(db,j,runner.Control(),lambda *a:None,BrowserCtx(),e.Queue(Parallel()),read),14)
        self.assertEqual(len(issued),3)
        self.assertEqual(received,issued[::-1])
        self.assertEqual(len(db.rows(j)),3)

    async def test_workflow(self):
        api = Gateway()
        q = e.Queue(api)
        q.probe()
        db = store.History(":memory:")
        self.addCleanup(db.conn.close)
        job = live.create(db, "CD2", dict(cfg, slots=3, attributes=True, rpm=10), 1)
        self.assertEqual(db.config(job)["slots"], 3)
        async def read(page, asin, days, detail):
            with patch.object(e, "parse_detail", side_effect=lambda *a,**k:parse_detail(*a,today=DAY,**k)):
                return e.parse(asin, URL, HTML, "", days)
        await asyncio.wait_for(live.pump(db, job, runner.Control(), lambda *a:None, BrowserCtx(), q, read), 10)
        self.assertEqual(api.body["price"], 19.99)
        self.assertTrue(api.body["title"] and api.body["image"] and api.body["stock"])
        self.assertNotIn("result", api.body)
        self.assertIn("已补属性", str(db.rows(job)))

    async def test_offline_chrome(self):
        import lab
        async with lab.async_playwright() as pw:
            ctx = await lab.launch(pw)
            try:
                await ctx.set_offline(True)
                page = await ctx.new_page()
                async def route(r):
                    if r.request.resource_type != "document":
                        await r.abort()
                    else:
                        await r.fulfill(status=200,content_type="text/html; charset=UTF-8",
                            body="<title>Test</title>"+HTML.replace("75001","93120"))
                await page.route("**/*", route)
                with patch.object(e, "parse_detail", side_effect=lambda *a,**k:parse_detail(*a,today=DAY,**k)):
                    row = await lab.one(page,A,5,True,attributes=True)
                self.assertEqual(row["price"],19.99)
                self.assertEqual(row["shipper"],"Amazon")
                self.assertTrue(row["delivery"] and row["stock"])
            finally:
                await ctx.close()

    async def test_identity_changes(self):
        import lab
        from unittest.mock import AsyncMock
        from types import SimpleNamespace
        task = dict(asin=A, id=0, lease="test", deliveryDays=5)
        target = "Z9DEMO0002"
        page = SimpleNamespace(url=URL)
        async def change():
            page.url = URL + "?private=123"
            return "<title>discard this</title>"
        async def content():
            return await change() if page.url == URL else HTML
        page.content = content
        with (patch.object(lab, "guard", return_value="Test"),
              patch.object(e, "parse_detail", side_effect=lambda *a,**k:parse_detail(*a,today=DAY,**k))):
            row = await lab.snapshot(page, task, attributes=True)
            self.assertEqual(row["price"], 19.99)
            self.assertEqual(row["addressCheck"], "网址参数变化")
            page.url = URL.replace(A, target)
            page.content = AsyncMock(return_value=HTML.replace(A, target))
            row = await lab.snapshot(page, task, attributes=True)
            await lab.verify_redirect(page, task, row)
            data = e.payload(task, row)
            self.assertTrue(data["asinRedirect"] and data["itemError"])
            self.assertEqual(data["observed"], target)
            page.url = URL
            page.content = AsyncMock(return_value=HTML)
            with self.assertRaises(lab.ItemIssue):
                await lab.verify_redirect(page, task, row)

    async def test_attribute_read_rechecks_final_page(self):
        import lab
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        target = "Z9DEMO0002"
        page = SimpleNamespace(url=URL, wait_for_load_state=AsyncMock(), content=AsyncMock())
        with (patch.object(lab, "guard", return_value="Test"),
              patch.object(lab, "navigate", return_value=SimpleNamespace(status=200)),
              patch.object(lab.asyncio, "sleep", new_callable=AsyncMock) as delay,
              patch.object(e, "parse_detail", side_effect=lambda *a,**k:parse_detail(*a,today=DAY,**k))):
            async def params(seconds):
                page.url = URL + "?changed=1"
            delay.side_effect = params
            page.content.return_value = HTML
            row = await lab.read_product(page, A, 5, attributes=True)
            self.assertEqual((row["result"], row["observed"]), ("ok", A))
            self.assertIn("同一 ASIN", row["addressCheck"])
            delay.side_effect = None
            page.url = URL.replace(A, target)
            page.content.side_effect = [HTML.replace(A, target)] * 2
            row = await lab.read_product(page, A, 5, attributes=True)
            self.assertTrue(row["asinRedirect"] and row["itemError"])
            self.assertEqual(row["observed"], target)
            page.content.side_effect = [HTML.replace(A, target), HTML]
            with self.assertRaises(lab.ItemIssue):
                await lab.read_product(page, A, 5, attributes=True)
            page.content.side_effect = None
            page.content.return_value = '<form action="/errors/validateCaptcha"></form>'
            with self.assertRaises(lab.Halt):
                await lab.read_product(page, A, 5, attributes=True)

    def test_failure(self):
        t = e.Queue(Gateway()).call("claim", {})["task"]
        with self.assertRaises(ValueError):
            e.validate(t, "CD1")
        self.assertTrue(e.parse(A, URL, "<html></html>", "", 5).get("retry"))
        r = dict(asin=A, result="error", itemError=True, note="timeout")
        self.assertNotIn("itemError", e.payload(t,r))
        self.assertEqual(e.receipt(dict(reason="timeout", dropped=False),r),"未补入")
        self.assertEqual(e.receipt(dict(reason="无库存", dropped=True),r),"新品已淘汰")

    def test_wrong_queue(self):
        with patch.object(Gateway, "call", return_value={"shop":"CD2"}), self.assertRaises(ValueError):
            e.Queue(Gateway()).probe()
