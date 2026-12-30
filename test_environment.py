import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import lab


class Environment(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = lab.ROOT / "runtime"
        path.mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=path)
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name)

    def test_seller(self):
        root = self.profile / "Default"
        root.mkdir()
        status = lambda: lab.seller_status(self.profile)
        self.assertEqual(status(), "未安装")
        prefs = root / "Secure Preferences"
        prefs.write_text("{", encoding="utf8")
        self.assertEqual(status(), "状态待确认")
        def configure(disabled):
            info = {"path": lab.SELLER_ID + "/5.0.7_0", "disable_reasons": disabled}
            prefs.write_text(json.dumps({"extensions": {"settings": {lab.SELLER_ID: info}}}))
        configure([])
        self.assertEqual(status(), "安装文件缺失")
        manifest = root / "Extensions" / lab.SELLER_ID / "5.0.7_0" / "manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("{}")
        self.assertEqual(status(), "已安装 5.0.7")
        configure([1])
        self.assertEqual(status(), "已停用 5.0.7")

    async def test_profile_and_sandbox(self):
        pw = MagicMock()
        launch = pw.chromium.launch_persistent_context = AsyncMock(return_value=MagicMock())
        with patch.object(lab, "PROFILE", self.profile):
            await lab.launch(pw, persistent=True)
        self.assertEqual(launch.await_args.args[0], str(self.profile))
        self.assertTrue(launch.await_args.kwargs["chromium_sandbox"])
        self.assertIn("--disable-extensions", launch.await_args.kwargs["ignore_default_args"])

    async def test_reuse_postal(self):
        page = MagicMock()
        loc = page.locator.return_value
        loc.is_visible = AsyncMock(return_value=False)
        loc.filter.return_value.count = AsyncMock(return_value=1)
        with patch.object(lab, "navigate", AsyncMock()), patch.object(lab, "guard", AsyncMock()), patch.object(lab.asyncio,"sleep", AsyncMock()):
            self.assertEqual(await lab.locate(page), "已沿用")
        loc.fill.assert_not_called()
        loc.click.assert_not_called()
