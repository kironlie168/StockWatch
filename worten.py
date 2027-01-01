"""WT3 uses the paired HTTPS gateway, never CD's French queue or a client-side HTTP endpoint."""
import asyncio
from datetime import datetime, timedelta
import re
import secrets
import time
from urllib.parse import urlsplit
import es_wattr
import es_wcheck
import lab
import store

SITE = "https://www.amazon.es"
MISSING = "亚马逊未找到该商品页，请核对 ASIN"


async def guard(page, status, headers):
    u = urlsplit(page.url)
    if u.scheme != "https" or u.netloc not in ("www.amazon.es", "amazon.es"):
        raise lab.Halt("Worten 站点不符")
    title = await page.title()
    if (re.match(r"/(?:ap|captcha|errors|validatecaptcha)/", u.path, re.I)
            or es_wcheck._CHALLENGE_TITLE.fullmatch(" ".join(title.split()))
            or await page.locator('#captchacharacters,#authportal-main-section,#ap_password:visible,'
                                  'form[action*="validateCaptcha"],form[action*="validateChallenge"],#challenge-container').count()):
        raise lab.Halt("验证页或登录页，停止访问")
    if status == 503 or re.fullmatch(r"(503|service unavailable|503 service unavailable)", title.strip(), re.I):
        raise lab.ServiceUnavailable(lab.retry_after(headers.get("retry-after")))
    if status in lab.TRANSIENT_HTTP or status == 202:
        raise lab.ItemIssue(f"HTTP {status} · 页面加载不完整")
    if status not in (200, 404):
        raise lab.Halt(f"HTTP {status} · 已停止访问")


async def locate(page):
    response = await page.goto(SITE + "/", wait_until="domcontentloaded", timeout=35000)
    await guard(page, response.status if response else 0, {})
    dest = page.locator("#glow-ingress-line2").filter(has_text=re.compile(r"\bPortugal\b", re.I))
    if await dest.count():
        return "已沿用"
    decline = page.locator("#sp-cc-rejectall")
    if await decline.is_visible():
        await decline.click()
    try:
        await page.locator("#nav-global-location-popover-link").click(timeout=6000)
        country = page.locator('#GLUXCountryList,select[name="countryCode"]').first
        await country.select_option(value="PT", force=True, timeout=6000)
        await asyncio.sleep(1)
        for sel in ("#GLUXConfirmClose", "#GLUXConfirmClose-announce", "#GLUXDoneButton input",
                    ".a-popover-footer .a-button-primary input"):
            if await page.locator(sel).first.is_visible():
                await page.locator(sel).first.click()
                break
        await dest.wait_for(timeout=9000)
    except Exception as exc:
        raise lab.Halt("请在星桥 Chrome 的 Amazon.es 收货国家选择 Portugal 后重试，未领取任务") from exc
    await guard(page, 200, {})
    return "已设置"


# Capture HTML, identity and visible plugin panels from the same document.
SNAPSHOT = r"""([asin,paths])=>{
 const read=path=>{
   const found=document.evaluate(path,document,null,XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,null);
   const rows=[];
   for(let i=0;i<found.snapshotLength;i++){
     const el=found.snapshotItem(i);
     if(el.getClientRects().length && el.innerText) rows.push(el.innerText.trim());
   }
   return [...new Set(rows.filter(Boolean))];
 };
 const cards=read("//*[text()[contains(.,'配送')]]/ancestor-or-self::*[contains(.,'ASIN') and contains(.,'"+asin+"') and string-length(.)<3500][1]");
 return [location.href,document.title,document.documentElement.outerHTML,cards,paths.map(read)];
}"""


def parse(rules, asin, snap, days, today):
    url, title, html, cards, (prices, dates) = snap
    rules.delivery_window.set(days)
    rules.business_date.set(today)
    # A single document is atomic. Queue.read still requires two identical
    # candidate snapshots with the same URL before accepting a redirect.
    signals = dict(asin=asin, url=url, title=title, body_len=len(html), stable_url=True)
    ok, reason, _ = rules._inspect_once(signals, None, html)
    if not ok:
        if "验证页" in reason or "登录页" in reason:
            raise lab.Halt(reason)
        return {"note": reason}
    def supplement(doc, unavailable):
        if unavailable:
            return {}
        values = {"配送方式": rules.fulfillment_from_panels(asin, cards)}
        if len(prices) == 1:
            values["价格"] = prices[0]
        if not doc.text("date") and not doc.text("delivery"):
            values["时效列表信息"] = dates
        if len(cards) == 1 and "卖家" in cards[0] and "价格" in cards[0]:
            values["_offer_card"] = cards[0]
        return values
    options = dict(procurement_only=True, check_probe=True) if rules is es_wcheck else {}
    data = rules.parse_detail(asin, html, supplement=supplement, **options)
    if data.get("stop"):
        reason = data["stop"]
        if reason.startswith(("未读取到配送地", "页面打不开")):
            raise lab.ItemIssue(reason)
        raise lab.Halt(reason)
    return data


class Queue:
    def __init__(self, client, attributes):
        if client.shop != "WT3":
            raise ValueError("Worten 店铺不符")
        self.client, self.shop, self.attributes = client, client.shop, attributes
        self.kind = "collect" if attributes else "check"
        self.rules = es_wattr if attributes else es_wcheck
        self.run = secrets.token_hex(10)
        self.pending = set()
        self.uncertain = False
        self.started = None

    def request(self, op, **extra):
        reply = self.client.call("worten", dict(op=op, shop=self.shop, kind=self.kind, run=self.run, **extra))
        if reply.get("shop") != self.shop or reply.get("ok") is not True:
            raise ValueError("Worten 回执店铺或状态不符")
        return reply

    def probe(self):
        status = self.request("probe")
        days = status.get("delivery_days")
        if (status.get("protocol") != 2 or type(days) is not int or not 1 <= days <= 60
                or self.attributes and (status.get("site"),status.get("shipTo")) != ("ES","PT")):
            raise ValueError("Worten 协议、站点或配送时限不符")
        self.clock = datetime.strptime(status["server_time"], "%Y-%m-%d %H:%M:%S")
        self.days, self.started = days, time.monotonic()

    def call(self, op, body):
        if op != "claim" or self.started is None:
            raise ValueError("请先核实 Worten 服务")
        if time.monotonic() - self.started > 60:
            self.probe()
        self.uncertain = True
        response = self.request("claim")
        task = response["task"]
        if task is not None:
            if (not isinstance(task,dict) or not str(task.get("id","")).isdigit()
                    or not store.ASIN.fullmatch(str(task.get("asin","")))
                    or (self.attributes and not isinstance(task.get("lease"),str))
                    or (self.attributes and not task.get("lease"))
                    or (not self.attributes and type(task.get("attempt")) is not int)
                    or str(task["id"]) in self.pending):
                raise ValueError("Worten 任务凭据无效")
            self.pending.add(str(task["id"]))
            task.update(deliveryDays=self.days, seconds=300)
        self.uncertain = False
        return response

    def finish(self):
        if self.pending or self.uncertain:
            result = self.request("release")
            if type(result.get("released")) is not int:
                raise ValueError("Worten 未完成任务释放未确认")

    async def read(self, page, asin, days, detail=True, *, on_ready=None):
        try:
            res = await page.goto(self.rules.offer_url(asin), wait_until="domcontentloaded", timeout=40000)
        except Exception as exc:
            if page.is_closed():
                raise
            raise lab.ItemIssue("页面打不开（网络或超时）") from exc
        status = res.status if res else 0
        await guard(page, status, res.headers if res else {})
        if on_ready:
            on_ready()
        paths = [self.rules._ELEMENTS[k][0] for k in ("价格", "时效列表信息")]
        prior = None
        for i in range(3):
            await asyncio.sleep(1.2 if not i else 1)
            await guard(page,status,{})
            snap = await page.evaluate(SNAPSHOT,[asin, paths])
            today = (self.clock + timedelta(seconds=time.monotonic()-self.started)).date()
            data = await asyncio.to_thread(parse, self.rules, asin, snap, days, today)
            if page.url != snap[0]:
                raise lab.ItemIssue("商品地址在读取时变化")
            note = data.get("note","")
            if status == 404 and note != MISSING:
                raise lab.ItemIssue("HTTP 404 与商品页不一致")
            if data.get("_redirect_candidate") or note == MISSING or note.startswith("已确认 ASIN 跳转至 "):
                if prior and prior[0] == snap[0] and prior[1] == data:
                    if data.get("_redirect_candidate"):
                        data = {"note":"已确认 ASIN 跳转至 "+data["_redirect_candidate"]}
                    break
                if i == 2:
                    raise lab.ItemIssue("商品身份未稳定")
            elif not note and not data.get("issue") and data.get("fulfillment"):
                break
            elif i and (self.attributes or not data.get("issue") or i==2):
                break
            prior = snap[0],data
        if data.get("evidence"):
            data["evidence"]["reads"] = i+1
        if data.get("note","").startswith(("页面加载不完整","浏览器没有返回","页面与领取的 ASIN 不符","页面缺少可核实的 ASIN")):
            target = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:[/?]|$)",snap[0])
            data = {"note":"页面与领取的 ASIN 不符" if "不符" in note else "页面加载不完整"}
            trace = (asin,[target[1] if target else "-"])
        else:
            trace = None
        transient = trace is not None or note.startswith(("浏览器没有返回","页面与未找到提示冲突"))
        return dict(asin=asin, result="error" if transient else "ok",label="待回传",note=data.get("note") or data.get("issue",""),
                    price=data.get("price"),title=data.get("title"),image=data.get("image"),url=snap[0],
                    readPath="Amazon.es · 葡萄牙",_detail=data,_trace=trace)

    async def report(self, task, row, deadline, on_retry):
        detail = row.pop("_detail", None)
        trace = row.pop("_trace", None)
        if row["asin"] != task["asin"] or str(task["id"]) not in self.pending:
            raise ValueError("Worten 商品或任务不符")
        if detail is None:
            # Never treat a blocked browser or an unknown transport error as missing stock.
            if row.get("operatorIssue"):
                return "保护中，任务结束时退回"
            detail = {"note":"页面打不开（网络或超时）"}
        item = self.rules.receipt(task,detail,trace) if self.attributes else self.rules.receipt(task,detail)
        for delay in (0,2,4,8):
            if time.monotonic()+delay+40>=deadline:
                raise TimeoutError("Worten 回传超时")
            if delay:
                await asyncio.sleep(delay)
            try:
                reply = await asyncio.to_thread(self.request,"report",item=item)
                break
            except OSError as exc:
                if delay==8 or isinstance(exc,PermissionError):
                    raise
                if on_retry:
                    on_retry("Worten 回传失败，沿用原回执重试")
        result = reply.get("result")
        if not isinstance(result,dict):
            raise ValueError("Worten 回执未确认")
        if self.attributes:
            if result.get("rejected")!=0 or (result.get("ok"),result.get("failed")) not in ((1,0),(0,1)):
                raise ValueError("Worten 补属性回执未确认")
            label = "图文已保存，采购待核实" if result.get("partial") else "属性已保存" if result["ok"] else "已记录未达标"
            failed = result["failed"]
        else:
            if tuple(result.get(k,0) for k in ("updated","failed","skipped")) not in ((1,0,0),(0,1,0),(0,0,1)):
                raise ValueError("Worten 盘点回执未确认")
            failed = result.get("failed") or result.get("skipped")
            label = "任务已撤回" if result.get("skipped") else "已记录未达标" if failed else "已盘点"
        self.pending.discard(str(task["id"]))
        transient = row["result"] == "error"
        row["note"] = item.get("note") or row.get("note","")
        row["label"] = label
        row["result"] = ("error" if transient or result.get("skipped") else
                         "empty" if item.get("thirdParty") or item.get("missingPage") or item.get("redirectAsin")
                         or item.get("stock")==0 else "late" if item.get("delivery")==0 else
                         "error" if failed else "ok")
        return label
