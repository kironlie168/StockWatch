import os, unittest, tempfile, csv, time, asyncio, json
from unittest.mock import patch, Mock
from pathlib import Path
import lab, store, runner
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

(store.ROOT / "runtime").mkdir(exist_ok=True)
os.environ["TEMP"] = os.environ["TMP"] = str(store.ROOT / "runtime")
cfg = dict(slots=8, days=5, recycle=5, light=True, rpm=60)


def items(n):
    return {f"B{i:09}": {} for i in range(n)}


def fake(a):
    return dict(asin=a, label="合格", result="ok", price="19.99", note="库存充足")


class Ctx:
    def __init__(self):
        self.pages = 0

    async def new_page(self):
        self.pages += 1

        class Page:
            def is_closed(self):
                return False

            async def close(self):
                pass

        return Page()


class Cases(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.db = store.History(self.path / "history.db")
        self.ctl = runner.Control()
        self.ctx = Ctx()
        self.pace = runner.Pace(60)
        self.pace.interval = 0.001
        self.emit = lambda *args: None

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_files(self):
        import openpyxl

        p = self.path / "sample.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["序号", "ASIN"])
        ws.append([1, "b09bff7xbt"])
        ws.append([2, "B09BFF7XBT"])
        wb.save(p)
        wb.close()
        self.assertEqual(store.read_ids(p), ["B09BFF7XBT"])
        p = self.path / "test.csv"
        p.write_text("ID,ASIN\n1,B09BFF7XBT\n2,B07LDH3TWM", "utf8")
        self.assertEqual(len(store.read_ids(p)), 2)
        self.assertRaises(ValueError, store.codes, "https://www.amazon.fr/")
        self.assertEqual(
            store.diff({"result": "ok", "price": "19.990"}, fake("a")), "一致"
        )
        self.assertEqual(
            store.diff({"result": "late", "price": 19.99}, fake("a")), "补货判断"
        )

    def test_readonly(self):
        responses = [
            json.dumps(
                dict(
                    operating=dict(settings=dict(deliveryDays=5)),
                    pushAlert={},
                    pulse={},
                    pressure=dict(items=[dict(asin="B09BFF7XBT")]),
                )
            ),
            "ASIN,新盘点,新采购价 EUR,采集时间\nB09BFF7XBT,ok,19.99,2026-12-30\nB07LDH3TWM,late,11,2026-12-30",
        ]
        from io import BytesIO

        with (patch.object(store.http, "build_opener") as op,
              patch.object(store, "server_context", return_value=None),
              patch.object(store, "server_host", return_value="192.0.2.1")):
            op.return_value.open.side_effect = [BytesIO(s.encode()) for s in responses]
            data, days = store.snapshot("CD1", 50)
            self.assertEqual(set(data), {"B09BFF7XBT", "B07LDH3TWM"})
            for call in op.return_value.open.call_args_list:
                self.assertEqual(len(call.args), 1)
                self.assertTrue(
                    call.args[0].startswith(
                        (
                            "https://192.0.2.1:8794/api/biz/summary?",
                            "https://192.0.2.1:8794/api/offers?",
                        )
                    )
                )

    async def test_resume(self):
        seen = set()
        j = self.db.create("test", cfg, items(100))

        async def read(p, a, *args):
            self.assertNotIn(a, seen)
            seen.add(a)
            if len(seen) == 20:
                self.ctl.stop.set()
            await asyncio.sleep(0.012)
            return fake(a)

        await runner.batch(self.db, j, self.ctl, self.emit, self.ctx, self.pace, read)
        self.db.conn.close()
        self.db = store.History(self.path / "history.db")
        self.assertEqual(sum(bool(r) for a, b, r in self.db.rows(j)), 20)
        self.ctl = runner.Control()
        self.ctl.pause.set()
        task = asyncio.create_task(
            runner.batch(self.db, j, self.ctl, self.emit, self.ctx, self.pace, read)
        )
        await asyncio.sleep(0.12)
        self.assertEqual(len(seen), 20)
        self.ctl.pause.clear()
        self.assertFalse(await task)
        self.assertEqual(len(seen), 100)
        self.assertGreater(self.ctx.pages, 16)
        self.db.export(j, self.path / "report.csv")
        with open(self.path / "report.csv", encoding="utf-8-sig") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 100)

    async def test_restart(self):
        from unittest.mock import AsyncMock, MagicMock

        j = self.db.create("test", cfg, items(1))
        first, second = MagicMock(), MagicMock()
        for ctx in (first, second):
            ctx.new_page = AsyncMock()
            ctx.route = AsyncMock()
            ctx.close = AsyncMock()
            ctx.pages = []
        first.browser.is_connected.return_value = False
        second.browser.is_connected.return_value = True

        async def recover(db, job, ctl, emit, ctx, pace):
            if ctx is first:
                raise runner.BrowserError("disconnect")
            db.record(j, "B000000000", fake("B000000000"))

        with (
            patch.object(lab, "async_playwright", return_value=MagicMock()),
            patch.object(lab, "launch", side_effect=[first, second]) as launch,
            patch.object(lab, "locate", new=AsyncMock()),
            patch.object(runner, "batch", recover),
        ):
            msg = await runner.execute(j, self.ctl, self.emit, self.path / "history.db")
        self.assertEqual(msg, "盘点完成")
        self.assertEqual(launch.await_count, 2)
        second.close.assert_awaited_once()

    async def test_halt(self):
        async def blocked(p, a, *args):
            raise lab.Halt("验证页")

        j = self.db.create("test", cfg, items(20))
        msg = await runner.batch(
            self.db, j, self.ctl, self.emit, self.ctx, self.pace, blocked
        )
        self.assertIn("验证", msg)
        self.assertTrue(all(r is None for a, b, r in self.db.rows(j)))

        async def missing(p, a, *args):
            return dict(fake(a), result="empty", label="待复核", note="缺项")

        msg = await runner.batch(
            self.db, j, runner.Control(), self.emit, self.ctx, self.pace, missing
        )
        self.assertIn("连续", msg)
        self.assertEqual(sum(bool(r) for a, b, r in self.db.rows(j)), 3)

    async def test_known_out_of_stock(self):
        async def no_offer(p, a, *args):
            return dict(
                fake(a),
                result="empty",
                label="待复核",
                note="缺项清零 · 无主报价 · 仅显示其他购买选项",
            )

        j = self.db.create("test", cfg, items(6))
        self.assertFalse(
            await runner.batch(
                self.db, j, self.ctl, self.emit, self.ctx, self.pace, no_offer
            )
        )
        self.assertTrue(
            all(r and r["result"] == "empty" for a, b, r in self.db.rows(j))
        )

    async def test_pacing(self):
        times = []
        gate = runner.Pace(60)

        async def wait():
            await gate.enter(self.ctl)
            times.append(time.monotonic())

        await asyncio.gather(*(wait() for _ in range(3)))
        self.assertGreaterEqual(min(b - a for a, b in zip(times, times[1:])), 0.995)

    async def test_chrome(self):
        images = []
        day = datetime.now().date() + timedelta(days=2)
        date = f"{day.day} {('janvier février mars avril mai juin juillet août septembre octobre novembre décembre'.split())[day.month - 1]}"

        async def local(route):
            a = route.request.url.split("/dp/")[-1][:10]
            html = f"""<html lang="fr-FR"><title>Test</title><span id="glow-ingress-line2">93120</span>
            <input type="hidden" id="ASIN" value="{a}"><span id="productTitle">Clavier design inspiré</span>
            <img id="landingImage" src="https://m.media-amazon.com/images/I/example.jpg">
            <div id="desktop_buybox"><div id="newAccordionRow"><div id="corePriceDisplay_desktop_feature_div">
            <span class="a-offscreen">19,99 €</span></div><div id="availability">En stock</div>
            <div>Expéditeur / Vendeur</div><span>Amazon</span>
            <div id="deliveryBlockMessage"><span data-csa-c-delivery-time="{date}">Livraison</span></div>
            </div></div></html>"""
            if route.request.resource_type == "image":
                images.append(route.request.url)
                await route.fulfill(
                    body=b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect width="16" height="16"/></svg>',
                    content_type="image/svg+xml",
                )
                return
            if a.endswith("0"):
                html = html.replace('id="landingImage"', 'id="imgBlkFront"')
            if route.request.resource_type == "document":
                await route.fulfill(body=html, content_type="text/html; charset=utf-8")
            else:
                await route.abort()

        async with lab.async_playwright() as pw:
            ctx = await lab.launch(pw, light=True)
            try:
                await ctx.set_offline(True)
                await ctx.route("**/*", local)
                j = self.db.create("test", cfg, items(8))
                msg = await runner.batch(
                    self.db, j, self.ctl, self.emit, ctx, self.pace
                )
                self.assertFalse(msg, msg)
                self.assertIn("https://m.media-amazon.com/images/I/example.jpg", images)
                rows = [r for a, b, r in self.db.rows(j)]
                self.assertEqual(rows[0]["readPath"], "完整读取")
                self.assertEqual(rows[1]["readPath"], "稳定快读")
                self.assertTrue(
                    all(
                        r
                        and r["result"] == "ok"
                        and r["price"] == "19.99"
                        and r.get("image", "").endswith("/example.jpg")
                        for r in rows
                    ),
                    rows[:1],
                )
            finally:
                await ctx.browser.close()


if __name__ == "__main__":
    unittest.main()
