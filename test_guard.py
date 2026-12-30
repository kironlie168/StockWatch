import unittest, os, lab
from pathlib import Path


class Guard(unittest.IsolatedAsyncioTestCase):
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
