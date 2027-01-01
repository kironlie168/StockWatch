import unittest, os, lab
from pathlib import Path
from unittest.mock import patch


class Guard(unittest.IsolatedAsyncioTestCase):
    async def test_high_gear_timeout_before_commit(self):
        from unittest.mock import MagicMock, AsyncMock
        p = MagicMock(url="about:blank")
        p.goto = AsyncMock(side_effect=TimeoutError())
        with self.assertRaises(lab.ItemIssue):
            await lab.navigate(p, lab.BASE + "/dp/B000000001", early=self.fail)
        p.remove_listener.assert_called_once()

    async def test_two_phase_navigation(self):
        import asyncio
        os.environ["TEMP"] = os.environ["TMP"] = str(lab.ROOT / "runtime")
        a = "B000000001"
        async with lab.async_playwright() as pw:
            ctx = await lab.launch(pw)
            try:
                await ctx.set_offline(True)
                for mode in ("normal", "wrong_id", "wrong_postal", "login", "late_challenge", "limited"):
                    with self.subTest(mode=mode):
                        p = await ctx.new_page()
                        seen = []
                        asin = a if mode != "wrong_id" else "B000000002"
                        postal = "75000" if mode == "wrong_postal" else "93120"
                        html = (f'<title>Product</title><span id="glow-ingress-line2">{postal}</span>'
                                f'<span id="productTitle">Test</span><input id="ASIN" value="{asin}">')
                        if mode == "login":
                            html += '<div id="authportal-main-section"></div>'
                        async def route(r):
                            if r.request.url.endswith("delay.js"):
                                await asyncio.sleep(.65)
                                js = "document.title='Robot Check'" if mode == "late_challenge" else "void 0;"
                                await r.fulfill(status=200, content_type="application/javascript", body=js)
                            else:
                                await r.fulfill(status=429 if mode=="limited" else 200, content_type="text/html",
                                                body=html + '<script defer src="/delay.js"></script>')
                        await p.route("**/*", route)
                        async def read(*args):
                            return dict(result="ok", asin=a)
                        with patch.object(lab, "stable_read", read):
                            task = lab.one(p, a, 5, True, on_early=lambda: seen.append("early"),
                                           on_ready=lambda: seen.append("full"))
                            if mode in ("login", "late_challenge", "limited"):
                                with self.assertRaises(lab.Halt):
                                    await task
                                self.assertEqual(seen, ["early"] if mode=="late_challenge" else [])
                            else:
                                await task
                                self.assertEqual(seen, ["early", "full"] if mode=="normal" else ["full"])
                        await p.unroute_all(behavior="wait")
                        await p.close()
            finally:
                await ctx.browser.close()

    async def test_chrome_load_failures_and_next_product(self):
        os.environ["TEMP"] = os.environ["TMP"] = str(lab.ROOT / "runtime")
        async with lab.async_playwright() as pw:
            ctx = await lab.launch(pw)
            try:
                await ctx.set_offline(True)
                p = await ctx.new_page()
                await p.route("**/*", lambda r: r.abort("failed"))
                with self.assertRaisesRegex(lab.ItemIssue, "ERR_FAILED") as caught:
                    await lab.one(p, "B01DEFB65K", 5, True)
                self.assertNotIn("https:", str(caught.exception))
                await p.unroute("**/*")
                for code in (408, 500, 502, 504, 403, 407, 429, 503):
                    with self.subTest(code=code):
                        await p.route("**/*", lambda r: r.fulfill(status=code, body="temporary"))
                        with self.assertRaises(lab.ItemIssue if code in lab.TRANSIENT_HTTP else lab.Halt):
                            await lab.one(p, "B01DEFB65K", 5, True)
                        await p.unroute("**/*")
                for body, expected in [("temporary", True), ("Access denied", False),
                                       ("<title>Robot Check</title>", False)]:
                    await p.route("**/*", lambda r: r.fulfill(status=503, body=body,
                        headers={"Retry-After":"90"}, content_type="text/html"))
                    with self.assertRaises(lab.Halt) as raised:
                        await lab.one(p, "B01DEFB65K", 5, True, on_early=lambda:None)
                    self.assertEqual(isinstance(raised.exception, lab.ServiceUnavailable),expected)
                    if expected:
                        self.assertEqual(raised.exception.delay,90)
                    await p.unroute("**/*")
                await p.route("**/*", lambda r: r.fulfill(
                    status=502, content_type="text/html", body="<title>Robot Check</title>"))
                with self.assertRaisesRegex(lab.Halt, "验证页"):
                    await lab.one(p, "B01DEFB65K", 5, True)
            finally:
                await ctx.browser.close()

    async def test_change_during_snapshot(self):
        os.environ["TEMP"] = os.environ["TMP"] = str(lab.ROOT / "runtime")
        a, b = "B000000001", "B000000002"
        task = dict(asin=a, id=1, lease="test", deliveryDays=5)
        html = ('<span id="glow-ingress-line2">93120</span><span id="productTitle">Test</span>'
                f'<input type="hidden" id="ASIN" value="{a}">')
        async with lab.async_playwright() as pw:
            ctx = await lab.launch(pw)
            try:
                await ctx.set_offline(True)
                p = await ctx.new_page()
                await p.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body=html))
                original = p.content
                for mode in ("query", "redirect", "unstable", "challenge"):
                    with self.subTest(mode=mode):
                        await p.goto(lab.BASE + "/dp/" + a)
                        calls = []
                        async def content():
                            stale = await original()
                            calls.append(1)
                            if len(calls) == 1 or mode == "unstable":
                                path = "/dp/" + (b if mode == "redirect" else a)
                                await p.evaluate("u => history.replaceState({}, '', u)", path + "?private=" + str(len(calls)))
                                if mode == "redirect":
                                    await p.evaluate("id => document.querySelector('#ASIN').value = id", b)
                                if mode == "challenge":
                                    await p.evaluate("document.title='Robot Check'")
                                return "<title>stale</title>"
                            return stale
                        with patch.object(p, "content", content):
                            if mode == "challenge":
                                with self.assertRaisesRegex(lab.Halt, "验证页"):
                                    await lab.snapshot(p, task)
                            elif mode == "unstable":
                                with self.assertRaises(lab.ItemIssue) as caught:
                                    await lab.snapshot(p, task)
                                self.assertNotIn("private", str(caught.exception))
                                self.assertEqual(len(calls), 2)
                            else:
                                row = await lab.snapshot(p, task)
                                self.assertEqual(len(calls), 2)
                                self.assertNotIn("private", row["addressCheck"])
                                self.assertEqual(bool(row.get("asinRedirect")), mode == "redirect")
                                if mode == "redirect":
                                    self.assertEqual(row["observed"], b)
                                else:
                                    self.assertIn("参数变化", row["addressCheck"])
            finally:
                await ctx.browser.close()

    async def test_missing_and_redirect_offline(self):
        os.environ["TEMP"] = os.environ["TMP"] = str(lab.ROOT / "runtime")
        asin = "B000000001"
        other = "B000000002"
        async with lab.async_playwright() as pw:
            ctx = await lab.launch(pw)
            try:
                await ctx.set_offline(True)
                p = await ctx.new_page()
                banner = "<title>Amazon.fr : Page introuvable</title><p>Vous cherchez quelque chose ?</p>"
                for status, html, expected in [
                    (404, banner, "商品页不存在"),
                    (200, banner, "商品页不存在"),
                    (404, "<title>Not Found</title>404", "HTTP 404"),
                    (404, banner + '<input id="ASIN">', "HTTP 404"),
                    (404, banner + '<form action="/validateCaptcha"></form>', "验证页"),
                    (404, banner + '<input id="ap_password">', "登录页"),
                    (404, banner + "<p>Access denied</p>", "HTTP 404"),
                    (403, banner, "HTTP 403"),
                    (429, banner, "HTTP 429"),
                    (503, banner, "HTTP 503"),
                ]:
                    with self.subTest(status=status, expected=expected):
                        await p.route("**/*", lambda r: r.fulfill(status=status, body=html,
                                      content_type="text/html; charset=utf-8"))
                        ready = []
                        if expected == "商品页不存在":
                            row = await lab.one(p, asin, 5, True, on_ready=lambda: ready.append(1))
                            self.assertEqual((row["label"], row["result"], row["observed"]),
                                             (expected, "empty", asin))
                            self.assertIs(row["pageMissing"], True)
                            self.assertIsNone(row["price"])
                            self.assertEqual(ready, [1])
                        else:
                            error = lab.ItemIssue if expected == "HTTP 404" and "Access denied" not in html else lab.Halt
                            with self.assertRaisesRegex(error, expected):
                                await lab.one(p, asin, 5, True, on_ready=lambda: ready.append(1))
                            self.assertFalse(ready)
                        await p.unroute("**/*")

                async def route(r):
                    await r.fulfill(status=200, content_type="text/html",
                        body=f'<span id="glow-ingress-line2">93120</span><span id="productTitle">Test</span>'
                             f'<input type="hidden" id="ASIN" value="{other}">')
                await p.route("**/*", route)
                # Chromium bypasses the offline route on a real 302's second leg.
                async def landing(page, url):
                    return await page.goto(url.replace(asin, other))
                with patch.object(lab, "navigate", landing):
                    row = await lab.one(p, asin, 5, True)
                self.assertEqual((row["label"], row["observed"], row["asin"]), ("ASIN 跳转", other, asin))
                self.assertTrue(row["asinRedirect"])
            finally:
                await ctx.browser.close()

    async def test_pages(self):
        os.environ["TEMP"] = os.environ["TMP"] = str(lab.ROOT / "runtime")
        async with lab.async_playwright() as pw:
            ctx = await lab.launch(pw)
            try:
                await ctx.set_offline(True)
                p = await ctx.new_page()
                for path, title, extra, code, problem in [
                    (
                        "/dp/B0FWD5H7SN",
                        "Clavier Gaming design inspiré du Japon : Amazon.fr: Jeux vidéo",
                        "",
                        "200",
                        "",
                    ),
                    ("/dp/B000000001", "Connexion USB - Clavier", "", "200", ""),
                    ("/ap/signin", "Amazon.fr", "", "200", "登录"),
                    ("/dp/B000000001", "Amazon.fr : Se connecter", "", "200", "登录"),
                    ("/dp/B000000001", "Amazon Sign-In", "", "200", "登录"),
                    (
                        "/dp/B000000001",
                        "Amazon.fr",
                        '<input id="ap_email_login">',
                        "200",
                        "登录",
                    ),
                    ("/dp/B000000001", "Robot check", "", "200", "验证"),
                    (
                        "/dp/B000000001",
                        "Amazon.fr",
                        '<div id="challenge-container"></div>',
                        "200",
                        "验证",
                    ),
                    ("/dp/B000000001", "Amazon.fr", "", "429", "HTTP 429"),
                ]:
                    with self.subTest(title=title, path=path):
                        html = f'<title>{title}</title><span id="glow-ingress-line2">93120</span>{extra}'
                        await p.route(
                            "**/*",
                            lambda r: r.fulfill(
                                status=int(code),
                                content_type="text/html; charset=utf-8",
                                body=html,
                            ),
                        )
                        res = await p.goto(lab.BASE + path)
                        if problem:
                            with self.assertRaisesRegex(lab.Halt, problem):
                                await lab.guard(p, res.status)
                        else:
                            self.assertEqual(await lab.guard(p, res.status), title)
                        await p.unroute("**/*")
            finally:
                await ctx.browser.close()


if __name__ == "__main__":
    unittest.main()
