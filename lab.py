import asyncio, re, time, csv, datetime as dt, json, os
from pathlib import Path
from urllib.parse import urlsplit
from playwright.async_api import async_playwright
from playwright.async_api import Error as PageError, TimeoutError as PageTimeout

from store import ROOT
from check import inspect_page
from france import plain

BASE = "https://www.amazon.fr"
ZIP = "93120"
PROFILE = ROOT / "data" / "chrome" / ("fr-" + ZIP)
SELLER_ID = "lnbmbgocenenhhhdojdielgnmeflbnfb"
SELLER_STORE = "https://chromewebstore.google.com/detail/" + SELLER_ID + "?hl=zh-CN"


def seller_status(profile=None):
    folder = (profile or PROFILE) / "Default"
    uncertain = False
    for name in ("Secure Preferences", "Preferences"):
        try:
            settings = json.loads((folder / name).read_text("utf-8-sig"))
            info = settings.get("extensions", {}).get("settings", {}).get(SELLER_ID)
            if not info:
                continue
            version = Path(info.get("path", "")).name
            if not re.fullmatch(r"\d+(?:\.\d+)*(?:_\d+)?", version):
                return "状态待确认"
            manifest = folder / "Extensions" / SELLER_ID / version / "manifest.json"
            if not manifest.is_file():
                return "安装文件缺失"
            disabled = info.get("disable_reasons") or info.get("state") == 0
            return ("已停用 " if disabled else "已安装 ") + version.split("_")[0]
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError, AttributeError):
            uncertain = True
    if uncertain or (folder / "Extensions" / SELLER_ID).exists():
        return "状态待确认"
    return "未安装"
SAMPLE = "B09BFF7XBT B07LDH3TWM B08HVSC3B7 B0052WS79W B0CQHW6YD8 B006GMTSD6"


class Halt(Exception):
    pass


class ServiceUnavailable(Halt):
    """Only an ordinary 503 document, never a login or challenge."""
    def __init__(self, delay=0):
        super().__init__("HTTP 503 · 服务暂不可用")
        self.delay = delay


def retry_after(value):
    if not value:
        return 0
    from email.utils import parsedate_to_datetime
    try:
        if value.strip().isdigit():
            return int(value)
        return max(0, int(parsedate_to_datetime(value).timestamp() - time.time()) + 1)
    except (TypeError, ValueError, OverflowError):
        return 0


class ItemIssue(Exception):
    """Discard this item's evidence. Do not stop other lanes or modify stock."""


class TransportFailure(Halt):
    """Connection failed before the site returned any main-document response."""


TRANSIENT_HTTP = {408, 500, 502, 504}
PROTECTED_HTTP = {401, 403, 407, 429, 503}


def classify_page_error(exc):
    """Only for browser operations, never CD requests, storage or parser failures."""
    if isinstance(exc, (Halt, ItemIssue)):
        return exc
    code = re.search(r"\bnet::(ERR_[A-Z0-9_]+)\b", str(exc))
    if code:
        name = code[1]
        if name.startswith(("ERR_CERT_", "ERR_SSL_", "ERR_PROXY_", "ERR_TUNNEL_",
                            "ERR_BLOCKED_", "ERR_ACCESS_DENIED", "ERR_NETWORK_ACCESS_DENIED",
                            "ERR_BAD_SSL_", "ERR_UNSAFE_", "ERR_INVALID_AUTH_")):
            return Halt(f"证书、代理或访问受限 · {name}")
        # Unknown network errors are not proof of a missing product.
        return ItemIssue(f"商品页网络加载失败 · {name}")
    if isinstance(exc, (PageTimeout, TimeoutError)):
        return ItemIssue("商品页加载或读取超时")
    if isinstance(exc, PageError):
        return ItemIssue("商品页崩溃" if "crash" in str(exc).lower() else "浏览器标签页读取失败")
    return exc


async def guard(page, status, postal=True, *, check_missing=False, service_error=False):
    if status != 200 and not (check_missing and status == 404):
        raise Halt(f"HTTP {status}，已停止访问")
    u = urlsplit(page.url)
    if u.hostname != "www.amazon.fr" or u.scheme != "https":
        raise Halt("站点不符")
    title, login, challenge = await asyncio.gather(
        page.title(),
        page.locator(
            "#authportal-main-section, #ap_email:visible, #ap_email_login:visible, #ap_password:visible"
        ).count(),
        page.locator(
            '#captchacharacters,form[action*="validateCaptcha"],#auth-captcha-image,form[action*="validateChallenge"],#challenge-container'
        ).count(),
    )
    if (
        u.path.startswith("/ap/")
        or login
        or re.fullmatch(
            r"\s*(?:amazon(?:\.fr)?\s*[-:|–]?\s*)?(?:sign[ -]?in|se connecter|connexion)(?:\s*[-:|–]?\s*amazon(?:\.fr)?)?\s*",
            title,
            re.I,
        )
    ):
        raise Halt("登录页，已停止访问")
    if challenge or re.search("captcha|robot check", title, re.I):
        raise Halt("验证页，已停止访问")
    if (re.search("access denied|too many requests|accès refusé", title, re.I)
            or (not service_error and (u.path.startswith("/errors/") or
                re.search("toutes nos excuses|désolé|sorry", title, re.I)))):
        raise Halt("站点错误页，已停止访问 · " + title[:70])
    if (
        postal
        and not await page.locator("#glow-ingress-line2")
        .filter(has_text=re.compile(r"\b93120\b"))
        .count()
    ):
        raise Halt("配送邮编未确认，已停止访问")
    return title


async def early_product_check(p, url, res, release):
    # A positive signal only schedules work. Never extract an offer here.
    if (not res or res.status != 200 or res.request.redirected_from
            or res.url != url or p.url != url or not product_id(url)):
        return
    try:
        handle = await p.wait_for_function("""() =>
            performance.getEntriesByType('navigation')[0]?.domContentLoadedEventStart > 0 ||
            (document.title.trim() && document.querySelector('#productTitle')?.textContent.trim()
             && document.querySelector('#glow-ingress-line2')?.textContent.includes('93120'))""",
            polling=90, timeout=3000)
        await handle.dispose()
        if p.url != url or not await p.evaluate("""asin => {
            const id = document.querySelector('#ASIN')?.value;
            return (!id || id === asin) && !!document.querySelector('#productTitle')?.textContent.trim()
                && performance.getEntriesByType('navigation')[0]?.domContentLoadedEventStart === 0;
        }""", product_id(url)):
            return
        title = await guard(p, 200, True)
        if p.url == url and title.strip() and not re.search(
                "404|introuvable|non trouvee|not found", plain(title)):
            release()
    except PageTimeout:
        return  # No early signal. The normal document check remains mandatory.


async def navigate(p, url, *, early=None):
    # Some pages are initially accepted (202) and navigate again on their own.
    # Never parse a 202 body or retry a login, a challenge or throttled response.
    import asyncio

    responses = asyncio.Queue()
    res = None

    def main_document(res):
        if res.request.is_navigation_request() and res.frame == p.main_frame:
            responses.put_nowait(res)

    p.on("response", main_document)
    try:
        try:
            if early is None:
                res = await p.goto(url, wait_until="domcontentloaded", timeout=45000)
            else:
                async with asyncio.timeout(45):
                    res = await p.goto(url, wait_until="commit", timeout=45000)
                    if res and res.status in PROTECTED_HTTP and res.status != 503:
                        raise Halt(f"HTTP {res.status}，已停止访问")
                    count = responses.qsize()
                    if res and res.status == 200 and responses.qsize() == 1:
                        await early_product_check(p, url, res, early)
                    await p.wait_for_load_state("domcontentloaded", timeout=45000)
                    if res and res.status != 202 and responses.qsize() != count:
                        # Do not use the old response status for a replacement document.
                        await guard(p, 200, False)
                        raise ItemIssue("商品文档在初检期间发生变化，需重新核验")
        except PageTimeout as exc:
            if product_id(url) and responses.empty():
                raise ItemIssue("商品页未响应，读取超时") from exc
            if product_id(url) and product_id(p.url):
                docs = []
                while not responses.empty():
                    docs.append(responses.get_nowait().status)
                if docs and docs[-1] == 200 and all(code == 200 or 300 <= code < 400 for code in docs):
                    await guard(p, 200, False)
                    raise ItemIssue("商品页加载超时") from exc
            raise
        if not res or res.status != 202:
            return res
        title = await p.title()
        if (
            re.search(
                "captcha|robot check|sign.in|connexion|se connecter|access denied",
                title,
                re.I,
            )
            or await p.locator(
                "#captchacharacters, #auth-captcha-image, #authportal-main-section,form[action*=validateCaptcha],form[action*=validateChallenge]"
            ).count()
        ):
            raise Halt("登录或验证页，已停止访问")
        async with asyncio.timeout(10):
            while True:
                next_doc = await responses.get()
                if next_doc.status == 202 or 300 <= next_doc.status < 400:
                    continue
                if next_doc.status not in (200, 404):
                    return next_doc
                await next_doc.finished()
                await p.wait_for_load_state("domcontentloaded")
                if p.url.split("#")[0] != next_doc.url.split("#")[0]:
                    if product_id(url) and product_id(p.url):
                        await guard(p, next_doc.status, False, check_missing=True)
                        raise ItemIssue("商品页跳转未完成，需重新核验")
                    raise Halt("页面跳转未完成")
                return next_doc
    except (TimeoutError, PageTimeout) as exc:
        if url == BASE + "/" and res is None and responses.empty():
            raise TransportFailure("亚马逊首页无响应") from exc
        if early and res is None and responses.empty():
            raise ItemIssue("商品页未响应，读取超时") from exc
        if early and res and res.status == 200:
            await guard(p, 200, False)
            raise ItemIssue("商品页加载超时") from exc
        raise Halt("页面加载或验证未完成，已停止访问")
    finally:
        p.remove_listener("response", main_document)


async def locate(p):
    res = await navigate(p, BASE + "/")
    await asyncio.sleep(1.2)
    await guard(p, res.status if res else 0, False)
    decline = p.locator("#sp-cc-rejectall")
    if await decline.is_visible():
        await decline.click()
    changed = False
    if (
        not await p.locator("#glow-ingress-line2")
        .filter(has_text=re.compile(r"\b93120\b"))
        .count()
    ):
        changed = True
        await p.locator("#nav-global-location-popover-link").click()
        await p.locator("#GLUXZipUpdateInput").fill(ZIP, timeout=20000)
        await p.locator("#GLUXZipUpdate input").first.click()
        await asyncio.sleep(1.8)
        for sel in [
            "#GLUXConfirmClose",
            "#GLUXConfirmClose-announce",
            "#GLUXZipConfirmationValue + input",
        ]:
            if await p.locator(sel).first.is_visible():
                await p.locator(sel).first.click()
                break
        await asyncio.sleep(2)
    for _ in range(16):
        await guard(p, 200, False)
        if (
            await p.locator("#glow-ingress-line2")
            .filter(has_text=re.compile(r"\b93120\b"))
            .count()
        ):
            break
        await asyncio.sleep(0.5)
    else:
        res = await p.reload(wait_until="domcontentloaded", timeout=25000)
        await guard(p, res.status if res else 0, False)
        await asyncio.sleep(2)
    await guard(p, 200)
    return "已设置" if changed else "已沿用"


async def launch(pw, light=False, *, persistent=False, profile=None, locale="fr-FR"):
    # Old callers may pass light=True. Always use visible Chrome and normal resource loading.
    if persistent:
        profile = profile or PROFILE
        profile.mkdir(parents=True, exist_ok=True)
        ctx = await pw.chromium.launch_persistent_context(
            str(profile), channel="chrome", headless=False, chromium_sandbox=True,
            locale=locale, no_viewport=True,
            ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages",
                                 "--disable-component-update", "--disable-background-networking"],
        )
    else:
        browser = await pw.chromium.launch(channel="chrome", headless=False, chromium_sandbox=True)
        ctx = await browser.new_context(locale=locale, no_viewport=True)
    ctx.set_default_timeout(9000)
    return ctx


from threading import Event


async def manage_environment(action, wt=False):
    import worten
    tmp = ROOT / "runtime"
    tmp.mkdir(exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(tmp)
    async with async_playwright() as pw:
        ctx = await launch(pw, persistent=True, locale="es-ES" if wt else "fr-FR")
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            if action == 1:
                if wt:
                    return "Portugal " + await asyncio.wait_for(worten.locate(page),70)
                result = await asyncio.wait_for(locate(page), 70)
                await page.goto("about:blank")
                return f"邮编{result} {ZIP}"
            url = {2: SELLER_STORE, 3: "chrome://extensions/", 4: (worten.SITE if wt else BASE) + "/"}[action]
            await page.goto(url, wait_until="commit", timeout=30000)
            while ctx.browser.is_connected() and ctx.pages:
                await asyncio.sleep(0.3)
            return "盘点 Chrome 已关闭"
        finally:
            if ctx.browser.is_connected():
                await ctx.close()


def codes(raw):
    ids = list(dict.fromkeys(re.split(r"[,，\s;；]+", raw.strip().upper())))
    if not 1 <= len(ids) <= 50 or any(not re.fullmatch("[A-Z0-9]{10}", a) for a in ids):
        raise ValueError("请输入 1 至 50 个十位 ASIN，空格或换行分隔")
    return ids


# Match the stable-read conditions of the CD Next Yingdao client.
PROBE = """() => {
 const one=s=>document.querySelector(s);
 const text=s=>(one(s)?.innerText||'').trim();
 const id=one('#ASIN')?.value, title=text('#productTitle');
 const box=text('#desktop_buybox')||text('#buybox');
 const src=one('#landingImage')?.getAttribute('src');
 if(document.readyState==='loading'||!id||!title||!box.includes('Amazon')||
 !box.includes('€')||!box.includes('Livraison')||!text('#glow-ingress-line2')||
 !one('#availability, #availabilityInsideBuyBox')||!src)return null;
 return [location.href,document.title,id,title,box,src];
}"""


def product_id(url):
    u = urlsplit(url)
    match = re.fullmatch(r"/(?:[^/]+/)?(?:dp|gp/product)/([A-Z0-9]{10})(?:/ref=[^/]*)?/?", u.path)
    return match[1] if match and u.scheme == "https" and u.netloc == "www.amazon.fr" else None


def navigating(exc):
    return any(s in str(exc) for s in ("Execution context was destroyed", "page is navigating",
                                       "Cannot find context with specified id"))


def inspect_attributes(task, url, html, title):
    import enrichment
    row = enrichment.parse(task["asin"], url, html, title, task["deliveryDays"])
    if row.get("stop"):
        raise Halt(row["stop"])
    if row.get("retry"):
        # Only reuse the inventory identity proof, never its price or availability.
        identity, stop = inspect_page(task, url, html, title)
        if stop:
            raise Halt(identity["note"])
        if identity.get("asinRedirect"):
            return dict(identity, itemError=True, label="ASIN 跳转"), False
    return row, False


async def snapshot(p, task, *, attributes=False):
    change = ""
    for attempt in range(2):
        url = p.url
        try:
            title = await guard(p, 200)
            if p.url == url:
                html = await p.content()
                if p.url == url:
                    reader = inspect_attributes if attributes else inspect_page
                    row, stop = await asyncio.to_thread(reader, task, url, html, title)
                    if stop:
                        raise Halt(row["note"])
                    if attributes:
                        await guard(p, 200)
                    if p.url == url:
                        if change:
                            row["addressCheck"] = change
                        return row
        except PageError as exc:
            if not navigating(exc):
                raise
        # Never reuse HTML captured across a navigation. Do not log query strings.
        await asyncio.sleep(.35)
        await guard(p, 200, False)
        old, new = product_id(url), product_id(p.url)
        change = ("网址参数变化" if old and url != p.url and urlsplit(url).path == urlsplit(p.url).path
                  else f"商品路径变化 {old or '未知'} → {new or '未知'}")
        if not new or attempt:
            raise ItemIssue(change + " · 未能稳定核验商品")
    raise ItemIssue("页面未稳定")


async def stable_read(p, task):
    previous = None
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        current = await p.evaluate(PROBE)
        if (
            current
            and current[2] == task["asin"]
            and current[0].split("?")[0] == BASE + "/dp/" + task["asin"]
        ):
            if current == previous:
                row = await snapshot(p, task)
                if (
                    row.get("result") == "ok"
                    and all(row.get(k) for k in ("price", "shipper", "title", "image"))
                    and current == await p.evaluate(PROBE)
                ):
                    return row
                return None
            previous = current
        else:
            previous = None
            if await p.evaluate("document.readyState==='complete'"):
                break
        await asyncio.sleep(0.32)
    return None


async def confirmed_missing(p, task, res, title):
    # Error documents often have no delivery header. This exception must
    # never be used to read a price, an offer or a redirected product.
    url = p.url
    asin = task["asin"]
    reason = f"HTTP {res.status} · 未确认商品页不存在"
    if (res.url.split("#")[0] != url.split("#")[0]
            or urlsplit(url).path.rstrip("/") not in (f"/dp/{asin}", f"/gp/product/{asin}")):
        raise ItemIssue(reason)
    await p.wait_for_load_state("load", timeout=45000)
    await asyncio.sleep(1.5)
    if await guard(p, res.status, False, check_missing=True) != title:
        raise ItemIssue(reason)
    text = plain(await p.locator("body").inner_text(timeout=3000))
    if re.search(r"captcha|robot check|access denied|automated access|"
                 r"entrez les caracteres|enter the characters", text):
        raise Halt(f"HTTP {res.status} · 验证页或访问受限，已停止访问")
    if (not re.search(r"vous cherchez quelque chose|page (?:est )?introuvable|"
                      r"page (?:que vous .{0,70})?(?:n.existe (?:pas|plus)|n.a pas ete trouvee)|"
                      r"looking for something|couldn.t find that page|page not found", text)
            or await p.locator("#productTitle,#ASIN,#desktop_buybox,#buybox,#add-to-cart-button").count()):
        raise ItemIssue(reason)
    html = await p.content()
    row, stop = await asyncio.to_thread(inspect_page, task, url, html, title)
    if stop:
        raise Halt(row["note"])
    if not row.get("pageMissing") or p.url != url:
        raise ItemIssue(reason)
    return dict(row, readPath=f"商品页核验 HTTP {res.status}")


async def one(p, a, days, detail=False, *, on_ready=None, on_early=None, attributes=False):
    # Monitor later top-level navigations too, including those during a re-read.
    blocked = []
    def response(res):
        if (res.status in PROTECTED_HTTP and res.request.is_navigation_request()
                and res.frame == p.main_frame):
            blocked.append(res)
    p.on("response", response)
    try:
        def early():
            if not blocked:
                on_early()
        return await read_product(p, a, days, detail, **({"attributes": True} if attributes else {}), on_ready=on_ready,
                                  early=early if on_early else None)
    except (PageError, ItemIssue) as exc:
        # A failed navigation may leave a login/challenge document visible.
        # Keep its protection even if Chromium also reports a load failure.
        if not blocked and not p.is_closed() and p.url.startswith(("https:", "http:")):
            try:
                await asyncio.wait_for(guard(p, 200, False), 2)
            except (PageError, TimeoutError):
                pass  # Closed/crashed tabs cannot be inspected.
        if isinstance(exc, ItemIssue):
            raise
        raise classify_page_error(exc) from exc
    finally:
        p.remove_listener("response", response)
        if blocked:
            for response in blocked:
                if response.status != 503:
                    raise Halt(f"HTTP {response.status}，已停止访问")
            try:
                await guard(p, 200, False, service_error=True)
                body = plain(await p.locator("body").inner_text(timeout=2500))
                if re.search(r"captcha|robot check|access denied|not a robot|automated access|"
                             r"enter the characters|saisissez les caracteres|acces refuse|"
                             r"too many requests|unusual traffic|vous n.etes pas un robot", body):
                    raise Halt("HTTP 503 · 验证页或访问受限，已停止访问")
            except (PageError, TimeoutError) as exc:
                raise Halt("HTTP 503 · 页面无法安全核验") from exc
            raise ServiceUnavailable(max(retry_after(r.headers.get("retry-after")) for r in blocked))


async def verify_redirect(p, task, row):
    if row.get("asinRedirect"):
        await asyncio.sleep(1)
        second = await snapshot(p, task)
        if not second.get("asinRedirect") or any(row.get(k)!=second.get(k)
                for k in ("observed","url","selectedAsin","mediaAsin")):
            raise ItemIssue("ASIN 跳转二次核验未通过，等待重试")


async def read_product(p, a, days, detail=False, *, on_ready=None, early=None, attributes=False):
    url = BASE + "/dp/" + a + "?psc=1"
    res = await navigate(p, url, early=early) if early else await navigate(p, url)
    status = res.status if res else 0
    if not status or status in TRANSIENT_HTTP:
        raise ItemIssue(f"商品页临时加载失败 · HTTP {status}" if status else "商品页无响应")
    title = await guard(p, status, False, check_missing=True)
    task = dict(id=0, lease="offline", asin=a, deliveryDays=days)
    missing = status == 404 or re.fullmatch(
        r"(?:amazon\.fr\s*[:|-]?\s*)?(?:404\s*[-:]?\s*)?"
        r"(?:page introuvable|page non trouvee|page not found)(?:\s*[-|:]\s*amazon\.fr)?",
        plain(title))
    if missing:
        row = await confirmed_missing(p, task, res, title)
    if on_ready is not None:
        on_ready()
    if attributes:
        if missing:
            return dict(row, asin=a, itemError=True, label="商品页不存在", result="empty", note="法国站商品页不存在")
        await p.wait_for_load_state("load", timeout=45000)
        initial = p.url
        for delay in (1.5, 2, 4):
            await asyncio.sleep(delay)
            row = await snapshot(p, task, attributes=True)
            if initial != p.url and product_id(initial) == product_id(p.url) == a:
                row.setdefault("addressCheck", "同一 ASIN 网址变化")
            if row.get("asinRedirect"):
                await verify_redirect(p, task, row)
                break
            if not row.get("retry") and not row.get("itemError"):
                break
        if row.get("retry"):
            raise ItemIssue(row["retry"])
        return dict(row, readPath="补属性完整读取")
    if not missing:
        row = await stable_read(p, task)
    if row is None:
        await p.wait_for_load_state("load", timeout=45000)
        # Keep the full post-load settling window, counting time spent probing.
        elapsed = await p.evaluate("""() => {
            const end = performance.getEntriesByType('navigation')[0]?.loadEventEnd;
            return end > 0 ? Math.max(0, performance.now() - end) : 0;
        }""")
        await asyncio.sleep(max(0, 1.5 - elapsed / 1000))
        row = await snapshot(p, task)
        if row.get("pageMissing"):
            raise ItemIssue("读取过程中页面变为缺页，需重新确认")
        row["readPath"] = "完整读取"
    elif not missing:
        row["readPath"] = "稳定快读"
    await verify_redirect(p, task, row)
    note = row.get("note", "")
    result = {"ok": "合格", "late": "配送超时", "empty": "缺货", "error": "待复核"}[
        row["result"]
    ]
    if row.get("thirdParty"):
        result = "非亚马逊发货"
    elif row.get("pageMissing"):
        result = "商品页不存在"
    elif row.get("asinRedirect"):
        result = "ASIN 跳转"
    elif "缺项" in note or "变化" in note:
        result = "待复核"
    elif result == "缺货" and re.search(r"库存不足|reste|plus que", note, re.I):
        result = "库存不足"
    elif result == "缺货" and "延迟" in note:
        result = "延迟发货"
    if detail:
        return dict(label=result, **row)
    return [
        result,
        row.get("price") or row.get("referencePrice") or "",
        row.get("shipper") or "",
        note.replace("缺项清零", "缺项"),
        row.get("title", ""),
    ]


async def run(raw=SAMPLE, n=2, days=5, stop=None, emit=print):
    ids = codes(raw)
    if n not in (1, 2, 3, 4, 6, 8) or not 1 <= days <= 60:
        raise ValueError("参数错误")
    stop = stop or Event()
    import os

    tmp = ROOT / "runtime"
    tmp.mkdir(exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(tmp)
    async with async_playwright() as pw:
        ctx = await launch(pw)
        try:
            first = await ctx.new_page()
            emit("核对法国站配送邮编 93120")
            await locate(first)
            emit("配送邮编 93120 已确认 · 正在盘点")
            pages = [first] + [
                await ctx.new_page() for _ in range(min(n, len(ids)) - 1)
            ]
            folder = ROOT / "reports"
            folder.mkdir(exist_ok=True)
            path = folder / (dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".csv")
            stream = iter(ids)
            limit = asyncio.Lock()
            start = time.monotonic()
            ready = start
            count = 0
            reviews = 0
            with path.open("x", encoding="utf-8-sig", newline="") as out:
                w = csv.writer(out)
                w.writerow(
                    [
                        "ASIN",
                        "秒",
                        "判断",
                        "页面价格 EUR",
                        "发货方",
                        "原因或时效",
                        "商品标题",
                        "邮编",
                        "配送窗口天数",
                        "完成时间",
                    ]
                )

                async def worker(page):
                    nonlocal count, ready, reviews
                    while not stop.is_set():
                        async with limit:
                            a = next(stream, None)
                            if not a:
                                return
                            await asyncio.sleep(max(0, ready - time.monotonic()))
                            if stop.is_set():
                                return
                            ready = time.monotonic() + 1.0
                        t = time.monotonic()
                        try:
                            data = await one(page, a, days)
                        except Exception as e:
                            stop.set()
                            data = ["中止", "", "", str(e).splitlines()[0][:180], ""]
                        row = [a, round(time.monotonic() - t, 2), *data]
                        w.writerow(
                            [
                                "'" + v
                                if isinstance(v, str)
                                and v.lstrip().startswith(("=", "-", "+", "@"))
                                else v
                                for v in row
                            ]
                            + [
                                ZIP,
                                days,
                                dt.datetime.now().isoformat(timespec="seconds"),
                            ]
                        )
                        out.flush()
                        count += 1
                        reviews += int(data[0] in ("中止", "待复核"))
                        emit(row)

                await asyncio.gather(*(worker(p) for p in pages))
            elapsed = time.monotonic() - start
            emit(
                ("已停止" if stop.is_set() else "已完成")
                + f" · {count}/{len(ids)} 件 · 待复核或中止 {reviews} 件 · 耗时 {elapsed:.1f} 秒 · {count * 60 / elapsed:.1f} 件/分（不含启动）"
            )
            return path
        finally:
            await ctx.browser.close()


if __name__ == "__main__":
    print(asyncio.run(run()))
