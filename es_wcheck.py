"""Worten Amazon.es → Portugal. Pure HTML and receipt rules from the local workflow."""
from html.parser import HTMLParser
import re, json, urllib.parse, uuid
from datetime import date, timedelta
from contextvars import ContextVar

delivery_window = ContextVar("window", default=5)
business_date = ContextVar("business_date", default=None)

def offer_url(asin):
    # 直接打开 /dp/ 可能停留在未选尺码的父商品。仍须核对实际购买框。
    return "https://www.amazon.es/dp/" + str(asin).strip().upper() + "?th=1&psc=1"


_CHALLENGE_TITLE = re.compile(
    r"(?:amazon(?:\.es)?(?:\s*[-:|–]\s*|\s+))?"
    r"(?:robot check|captcha|no soy un robot|automated access|verificaci[oó]n(?: de seguridad| humana| requerida| en dos pasos| en 2 pasos)?"
    r"|iniciar sesi[oó]n|inicio de sesi[oó]n|identif[ií]cate|sign[ -]?in|two-step verification"
    r"|introduce los caracteres(?: que (?:ves|aparecen) (?:en la imagen|a continuación))?)[.!]?"
    r"(?:\s*(?:[-:|–]| en | to )\s*amazon(?:\.es)?)?", re.I)


def page_ok(signals):
    url = urllib.parse.urlsplit(str(signals.get("url") or ""))
    title = str(signals.get("title") or "").strip()
    # 商品名也会出现 verificación（例如 Safescan 验钞机），只匹配整条验证提示。
    if re.search(r"/(?:ap|captcha|validatecaptcha|errors)(?:/|$)", url.path, re.I):
        return False, "验证页、登录页或错误页，请检查浏览器（页面地址）"
    if _CHALLENGE_TITLE.fullmatch(" ".join(title.split())):
        return False, "验证页或登录页，请人工检查浏览器（页面标题）"
    if url.scheme != "https" or url.netloc not in ("www.amazon.es", "amazon.es"):
        return False, "浏览器没有返回西班牙站安全商品页"
    if (not re.fullmatch(r"/(?:[^/]+/)?(?:dp|gp/product)/[A-Z0-9]{10}(?:/ref=[^/]*)?/?", url.path, re.I) or
            not re.search(r"/(?:dp|gp/product)/" + re.escape(signals["asin"]) + r"(?:/|$)", url.path, re.I)):
        return False, "页面与领取的 ASIN 不符" if url.hostname in ("www.amazon.es", "amazon.es") and "/dp/" in url.path else "浏览器没有返回商品页，请检查登录与网络"
    if title.casefold().strip() in ("documento no encontrado", "page not found"):
        return False, "亚马逊未找到该商品页，请核对 ASIN"
    if not int(signals.get("body_len") or 0):
        return False, "浏览器没有返回网页内容"
    if not title or int(signals.get("body_len") or 0) < 5000:
        return False, "页面加载不完整"
    return True, ""


# 盘点应用没有元素库，使用采集应用的同一组 XPath。
_ELEMENTS = {
    "商品标题": ('//span[@id="productTitle"]', 'id="productTitle"'),
    "价格": ('//div[contains(@class,"rank-number-box")]/div/div/span[contains(@class,"exts-color-border-black")][contains(@class,"el-tooltip__trigger")]', 'rank-number-box'),
    "库存信息": ('(//form//div[@id="availability"])[1]', 'id="availability"'),
    "时效列表信息": ('//form//div[@class="a-spacing-base"]//span[1][@class="a-text-bold"]', 'a-spacing-base'),
}


def fulfillment_from_panels(asin, panels):
    # 只认同一 ASIN 卡片中的配送字段，不从卖家、Prime、广告或推荐区推断。
    codes = set()
    for panel in panels or []:
        text = " ".join(str(panel).split())
        ids = set(re.findall(r"\bASIN\s*[:：]?\s*([A-Z0-9]{10})(?![A-Z0-9])", text, re.I))
        if {v.upper() for v in ids} != {asin}:
            continue
        for code in re.findall(r"配送(?:方式)?\s*[:：]?\s*([A-Za-z]+)(?![A-Za-z0-9_-])", text):
            codes.add(code.upper())
    if len(codes) == 1:
        code = next(iter(codes))
        if code in ("AMZ", "FBA", "FBM", "MFN"):
            return code
    return None


def _inspect_once(signals, page, html, validate_only=True):
    """关闭页面前取可见元素。无插件、元素库失效或元素超时时仍可解析 HTML。"""
    ok, reason = page_ok(signals)
    captured = {}
    # Only a matching URL and a confirmed different variant are evidence of a redirect.
    if reason == "页面与领取的 ASIN 不符" and html and int(signals.get("body_len") or 0) >= 5000:
        u = urllib.parse.urlsplit(signals["url"])
        target = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)", u.path, re.I)
        if target and u.scheme == "https" and re.fullmatch(r"/(?:[^/]+/)?(?:dp|gp/product)/[A-Z0-9]{10}(?:/ref=[^/]*)?/?", u.path, re.I):
            other = target.group(1).upper()
            doc = Detail()
            doc.feed(html)
            doc.close()
            if (other != signals["asin"] and doc.selected == {other} and not doc.needs_option
                    and not doc.challenge and doc.text("title") and re.search(r"\bPortugal\b", doc.text("ship"), re.I)
                    and (not doc.detail_asins or doc.detail_asins == {other})
                    and all(m == other and parent != signals["asin"] for m, parent in doc.media_pairs)
                    and not parse_detail(other, html).get("stop")):
                reason = "已确认 ASIN 跳转至 " + other
    if reason == "亚马逊未找到该商品页，请核对 ASIN" and (not html or re.search(
            r"validateCaptcha|captchacharacters|ap_password|ap_email_login|<title[^>]*>\s*(?:503|502|504|service unavailable)", html, re.I)):
        reason = "验证页或页面打不开，请先检查浏览器"
    if reason == "亚马逊未找到该商品页，请核对 ASIN":
        doc = Detail()
        doc.feed(html)
        doc.close()
        path = urllib.parse.urlsplit(signals["url"]).path
        if (not html.strip() or doc.login or doc.challenge or not re.fullmatch(r"/(?:dp|gp/product)/" + re.escape(signals["asin"]) + "/?", path, re.I)
                or doc.text("title") or doc.selected or doc.detail_asins or doc.media_pairs or doc.images):
            reason = "页面与未找到提示冲突，请复查商品页"
    if not ok or not html:
        if not html and ok:
            reason = "浏览器没有返回网页内容"
        return False, reason, captured
    if validate_only:
        return True, "", captured
    raise ValueError("需要完整快照")


_OTHER_OFFER = re.compile(r"^(?:used(?:_|buy|only|accordion|offer|price)|renewed(?:_|buy|accordion)|snsAccordion|subscriptionPrice|subscribeAndSave)", re.I)


class Detail(HTMLParser):
    """只取详情页主商品，排除推荐区、脚本、旧价和隐藏模板。"""
    void = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.stack = []
        self.fields = {}
        self.offers = {}
        self.check_probe = False
        self.box_seen = False
        self.has_other = False
        self.scan_active_rows = False
        self.no_featured = False
        self.images = []
        self.selected = set()
        self.box_asins = set()
        self.purchase_depth = None
        self.challenge = False
        self.login = False
        self.media_pairs = set()
        self.needs_option = False
        self.detail_asins = set()
        self.detail_key = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        key = a.get("id") or ""
        classes = (a.get("class") or "").split()
        parent = self.stack[-1][1] if self.stack else ""
        offer = self.stack[-1][2] if self.stack else ""
        if (parent == "hidden" or tag in ("script", "style", "template", "noscript")
                or "aok-hidden" in classes or "a-hidden" in classes or "a-text-price" in classes or "hidden" in a
                or "display:none" in (a.get("style") or "").replace(" ", "").lower()
                or key.startswith(("seller-sprite", "sellersprite", "olpLinkWidget", "aod-ingress", "similarities", "sp_detail"))):
            field = "hidden"
        elif _OTHER_OFFER.match(key):
            self.has_other = True
            field = "hidden"
        else:
            field = parent
            if key in ("desktop_buybox", "buybox", "buybox_feature_div", "qualifiedBuybox", "buyboxAccordion"):
                self.box_seen = True
            if key.startswith("newAccordionRow") or (not offer and key == "qualifiedBuybox"):
                # 同名节点也要隔离，禁止混用两家报价。
                offer = len(self.offers) + 1
                self.offers[offer] = {"active": "a-accordion-active" in classes}
            elif self.scan_active_rows and not offer and "a-accordion-active" in classes:
                offer = len(self.offers) + 1
                self.offers[offer] = {"active": True}
            if self.check_probe and offer and key in ("price_inside_buybox", "newBuyBoxPrice", "price_inside_buybox_feature_div"):
                field = "prices" if key.endswith("_div") else "price"
            if key == "fod-cx-message-with-learn-more":
                field = "featured"
            elif offer and tag == "div" and "a-spacing-base" in classes and not field:
                field = "option"
            if "unselectedDims" in classes:
                self.needs_option = True
            if key == "ASIN" and a.get("value"):
                self.selected.add(a["value"].strip().upper())
                if self.purchase_depth is not None:
                    self.box_asins.add(a["value"].strip().upper())
            if key in ("desktop_buybox", "buybox", "buybox_feature_div", "qualifiedBuybox",
                       "buyboxAccordion", "desktop_qualifiedBuyBox", "addToCart", "rightCol"):
                if self.purchase_depth is None:
                    self.purchase_depth = len(self.stack)
            if tag == "tr":
                self.detail_key = ""
            if tag == "th" and ("prodDetSectionEntry" in classes or "a-color-secondary" in classes):
                self.detail_key = ""
                field = "detail_key"
            elif tag == "td" and self.detail_key == "ASIN" and any(t[0] == "tr" for t in self.stack):
                field = "detail_asin"
            elif key == "productTitle":
                field = "title"
            elif key in ("glow-ingress-line2", "contextualIngressPtLabel_deliveryShortLine"):
                field = "ship"
            elif key in ("landingImage", "imgBlkFront", "ebooksImgBlkFront", "main-image") and tag == "img":
                self.images.extend([a.get("data-old-hires"), a.get("src")])
                try:
                    urls = json.loads(a.get("data-a-dynamic-image") or "{}")
                    if isinstance(urls, dict):
                        self.images.extend(urls.keys())
                except ValueError:
                    pass
            elif key in ("fulfillerInfoFeature_feature_div", "tabular-buybox", "merchantInfoFeature_feature_div", "merchant-info") or a.get("data-feature-name") in ("shipsFrom", "shipsFromSoldBy", "soldBy"):
                field = "ship_row"
            elif key == "availabilityInsideBuyBox_feature_div":
                field = "stock_container"
            elif key in ("availability", "availabilityInsideBuyBox") or (self.check_probe and offer and key in ("availability-string","availability_feature_div")):
                field = "stock"
            elif offer and field in ("", "option") and "a-color-success" in classes:
                field = "stock_badge"
            elif (self.check_probe and offer and key in ("delivery-message","mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE")) or key in ("deliveryBlockMessage", "ddmDeliveryMessage", "fast-track") or key.startswith("mir-layout-DELIVERY_BLOCK"):
                field = "delivery"
            elif key in ("corePrice_feature_div", "corePriceDisplay_desktop_feature_div"):
                field = "prices"
            elif key in ("priceblock_ourprice", "priceblock_dealprice") or (
                    parent == "prices" and "a-offscreen" in classes):
                field = "price"
            if a.get("data-csa-c-delivery-time") and (field == "delivery" or offer):
                self.offers.setdefault(offer, {}).setdefault("date", []).append(a["data-csa-c-delivery-time"])
            if key == "add-to-cart-button" and "disabled" not in a and a.get("aria-disabled") != "true":
                self.offers.setdefault(offer, {})["buy"] = True
        if (field != "hidden" and tag == "input" and (a.get("type") or "").lower() != "hidden"
                and {key, a.get("name")} & {"ap_password", "ap_email", "ap_email_login"}):
            self.login = True
        if field != "hidden" and (
                (tag == "input" and key.lower() == "captchacharacters" and (a.get("type") or "").lower() != "hidden")
                or (tag == "form" and "validatecaptcha" in (a.get("action") or "").lower())):
            self.challenge = True
        if tag not in self.void:
            self.stack.append((tag, field, offer))

    def handle_data(self, data):
        if not self.stack:
            return
        tag, field, offer = self.stack[-1]
        if offer and field not in ("hidden", "price", "prices") and data.strip():
            self.offers[offer].setdefault("visible", []).append(" ".join(data.split()))
        # 图片模块明确给出媒体 ASIN 和父 ASIN 的配对。推荐区和其它脚本不能证明归属。
        if tag == "script" and "ImageBlockBTF" in data:
            self.media_pairs.update(re.findall(
                r'"mediaAsin"\s*:\s*"([A-Z0-9]{10})"\s*,\s*"parentAsin"\s*:\s*"([A-Z0-9]{10})"', data))
        if field == "detail_key":
            self.detail_key += data.strip().upper()
        if field == "detail_asin" and re.fullmatch("[A-Z0-9]{10}", data.strip()):
            self.detail_asins.add(data.strip())
        if field == "featured" and "ofertas destacadas no disponibles" in data.lower():
            self.no_featured = True
        if field in ("title", "ship"):
            self.fields.setdefault(field, []).append(data)
        elif field in ("stock", "stock_container", "stock_badge", "ship_row", "price", "delivery", "option"):
            self.offers.setdefault(offer, {}).setdefault(field, []).append(data)

    def handle_endtag(self, tag):
        for n in range(len(self.stack)-1, -1, -1):
            if self.stack[n][0] == tag:
                if self.purchase_depth is not None and n <= self.purchase_depth:
                    self.purchase_depth = None
                del self.stack[n:]
                return

    def text(self, key):
        return " ".join(" ".join(self.fields.get(key, [])).split())

    def choose_offer(self):
        # 一个购买框内取齐三项。没有独立新品框时不能用中心栏参考价拼接二手库存。
        if self.no_featured:
            return "无推荐报价，请查看其他购买选项"
        groups = [v for name, v in self.offers.items() if name]
        active = [v for v in groups if v["active"]]
        if len(active) == 1:
            chosen = active[0]
        elif len(groups) > 1:
            return "多个新品购买框，未确认选中报价"
        elif groups:
            chosen = groups[0]
        elif self.has_other:
            return "未确认新品购买框，请核实选中的报价后重采"
        else:
            chosen = self.offers.get("", {})
        self.fields.update(chosen)
        return ""


def _seller_name(name):
    value = " ".join(name.casefold().split())
    return "amazon" if value in ("amazon", "amazon.es") else value


def _verified_price(asin, doc, captured, sellers):
    card = captured.get("_offer_card")
    code = captured.get("配送方式")
    if (not card or len(sellers) != 1 or doc.selected != {asin} or not doc.fields.get("buy")
            or doc.text("price") or code not in ("AMZ", "FBA")
            or fulfillment_from_panels(asin, [card]) != code
            or re.findall(r"\bASIN\s*[:：]?\s*([A-Z0-9]{10})\b", card, re.I) != [asin]
            or re.search(r"二手|翻新|订阅|最低价|起售|\b(?:used|renewed|usado|reacondicionado)\b", card, re.I)):
        return None
    if doc.check_probe:
        # Accept a separated price between seller and fulfillment only with a matching price badge.
        if captured.get("价格") and re.search(r"卖家\s*[:：].{1,100}?\s+价格\s*[:：]",card):
            card = re.sub(r"(卖家\s*[:：]\s*[^:：|]{1,90}?)\s+(价格\s*[:：]\s*(?:€\s*\d+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?\s*€))\s+(配送(?:方式)?\s*[:：]\s*(?:AMZ|FBA))(?=\s|$)",r"\1 \3 \2",card)
    names = re.findall(r"卖家\s*[:：]\s*(.{1,100}?)\s*配送(?:方式)?\s*[:：]", card)
    if len(names) != 1 or _seller_name(names[0]) not in sellers or ("amazon" in sellers) != (code == "AMZ"):
        return None
    # 只读明确标为价格的单一欧元值，不从库存表、FBA费用或其他卖家列表取价。
    parts = re.split(r"(?<![\u4e00-\u9fff])价格\s*[:：]\s*", card)
    if len(parts) != 2:
        return None
    amount = re.match(r"(€\s*\d+(?:[.,]\d{2})?|\d+(?:[.,]\d{2})?\s*€)(?=\s|$)", parts[1])
    if not amount or re.match(r"\s*(?:[-–至/€\d]|a\s+€|to\s+€)", parts[1][amount.end():], re.I):
        return None
    price = parse_price(amount.group(1))
    if captured.get("价格") and parse_price(captured["价格"]) != price:
        return None
    return price


def resolve_es_shipping(doc, plugin, seller_names=None):
    """只在当前新品框内核实西班牙站发货方。卖家本身不能证明发货方。"""
    text = doc.text("ship_row").casefold().strip(" :.")
    combined = r"(?:remitente\s*/\s*vendedor|vendido y enviado por|enviado y vendido por)"
    labels = r"(?<!\w)(" + combined + r"|remitente|enviado por|envíos? desde|vendido por|vendedor)(?!\w)\s*:?\s*"
    # 部分单次购买框只展示文本，没有固定的发货行 ID。只核对同一新品框，
    # 且需要插件同时识别配送方式，不能把其它报价或卖家名当作发货方。
    if plugin and not re.search(r"\b(?:remitente|enviado por|envíos? desde|vendido y enviado por|enviado y vendido por)\b", text):
        lines = doc.fields.get("visible", [])
        visible = "\n".join(lines).casefold()
        sender = combined + r"|remitente|enviado por|envíos? desde"
        rows = re.findall(r"^(?:" + sender + r")(?=[:\s])\s*:?\s*[^\n]+", visible, re.M)
        if len(rows) > 1:
            return None, "新品发货方信息冲突"
        if rows:
            candidate = " ".join(rows[0].split())
            if not re.fullmatch(sender, candidate) and not candidate.endswith("/"):
                text = (candidate + " " + text).strip()
    parts = re.split(labels, text)
    senders, sellers, names = set(), set(), set()
    foreign = False
    for label, raw in zip(parts[1::2], parts[2::2]):
        value = re.split(r"\s+(?:devoluciones|embalaje|pago|opciones de regalo)\b", raw)[0].strip(" :.")
        if not value:
            continue
        amazon = value in ("amazon", "amazon.es")
        if label not in ("vendido por", "vendedor"):
            if re.fullmatch(r"amazon (?:us|eu)(?: s\.?à r\.?l)?", value):
                foreign = True
            elif (("amazon" in value and not amazon) or len(value)>90 or
                  re.search(r"no disponible|desconocido|cargando|no indicado|ver detalles|información|pendiente|sin datos|unknown|^[-–—.]+$", value)):
                return None, "未确认 Amazon 发货"
        if label not in ("vendido por", "vendedor"):
            # 配送模块混入按钮、状态、地址或占位符时不作为第三方发货证据。
            if not amazon and not foreign and (
                    not re.fullmatch(r"[a-z0-9áéíóúüñ][a-z0-9áéíóúüñ &'.+_-]{1,79}", value)
                    or not re.search(r"[a-záéíóúñ]", value)
                    or value in ("null", "none", "n.a", "desconocido", "sin indicar", "no especificado")
                    or re.search(r"\b(?:ver|más información|detalles|disponible|gratis|entrega|envío|stock|añadir|cesta|comprar|dirección|selecciona|error|devoluciones|pago|pendiente|consultar|actualizar)\b", value)):
                return None, "未确认 Amazon 发货"
            names.add("amazon" if amazon else value)
            senders.add(amazon)
        if re.fullmatch(combined, label) or label in ("vendido por", "vendedor"):
            sellers.add(amazon)
            if seller_names is not None:
                seller_names.add(_seller_name(value))
    if len(names)>1 or len(senders)>1 or len(sellers)>1:
        return None, "新品发货方信息冲突"
    if foreign:
        return "FOREIGN", ""
    if senders == {True} and plugin in ("AMZ", "FBA"):
        # 两者均由 Amazon 发货，卖家不同不影响配送资格。
        return plugin, ""
    if plugin in ("FBM", "MFN") and not senders:
        return None, "配送证据冲突或不足，仅插件提示第三方"
    native = None
    if senders == {False}:
        native = "FBM"
    elif senders == {True} and sellers:
        native = "AMZ" if sellers == {True} else "FBA"
    if native == "FBM" and plugin == "MFN":
        return native, ""
    if plugin and ((native and plugin != native) or (senders == {True} and plugin not in ("AMZ","FBA"))):
        return None, "配送标签与新品发货信息冲突"
    # Plugin-only labels cannot certify the active offer.
    return native, ""


def parse_detail(asin, html, procurement_only=False, captured=None, log_info=None, supplement=None, check_probe=False):
    # Stop before sending a product rejection when redirected to sign-in or service errors.
    heading = re.search(r"<title\b[^>]*>([^<]*)</title>", str(html or ""), re.I)
    if heading:
        title = " ".join(heading.group(1).split())
        if _CHALLENGE_TITLE.fullmatch(title):
            return {"stop": "验证页或登录页，请检查浏览器（页面标题）"}
        if re.fullmatch(r"(?:(?:503|502|504)(?:\s+[-:]?\s*)?)?(?:service unavailable|bad gateway|gateway timeout|service temporarily unavailable)|50[234]", title, re.I):
            return {"stop": "页面打不开，请检查服务状态"}
    doc = Detail()
    doc.check_probe = check_probe
    doc.feed(str(html or ""))
    doc.close()
    if doc.login:
        return {"stop": "登录页，请恢复西班牙站会话和葡萄牙收货地址"}
    if doc.challenge:
        return {"stop": "验证页，请检查浏览器后重新运行"}
    ship = doc.text("ship")
    if ship and (not re.search(r"\bPortugal\b", ship, re.I) or
                 re.search(r"\b(?:España|Spain|Francia|France|Alemania|Italia|China|Bélgica)\b", ship, re.I)):
        return {"stop": "无法确认配送至葡萄牙，请检查 Amazon 收货地点"}
    if not ship:
        return {"stop": "未读取到配送地，请确认亚马逊页面显示 Portugal"}
    # 新版折叠框可能没有 newAccordionRow。仅在常规框缺失且有其它选项时重读，
    # 不把中心栏参考价、未选中的报价或二手区的字段拼到新品中。
    if doc.has_other and not any(doc.offers) and "a-accordion-active" in str(html):
        scan = Detail()
        scan.check_probe = check_probe
        scan.scan_active_rows = True
        scan.feed(str(html))
        scan.close()
        for key, row in scan.offers.items():
            labels = [s.casefold().strip(" :") for s in row.get("visible", [])]
            if (key and "comprar nuevo" in labels[:3] and row.get("buy") and row.get("price")
                    and not any(s.startswith(("comprar usado", "comprar de segunda mano", "suscríbete y ahorra")) for s in labels)):
                doc.offers[key] = row
    issue = doc.choose_offer()
    offer_error = issue
    captured = captured or {}
    # 购买框停在父商品时，页面仍可显示目标子款的图片和参考价。
    # 此时不能选任意尺码，也不能按缺货写入或用其它规格的标题图文核对。
    if len(doc.media_pairs) == 1:
        media, parent = next(iter(doc.media_pairs))
        if media == asin and parent != asin and doc.selected == {parent}:
            reason = "未选规格" if doc.needs_option else "购买框仍是父商品"
            detail = next(iter(doc.detail_asins)) if len(doc.detail_asins) == 1 else ""
            text = reason + "，目标款的库存和配送时效无法确认"
            if detail and detail != asin:
                text += "。详情表显示另一款 " + detail
            return {"note": text}
    if doc.selected and doc.selected != {asin}:
        failure = {"note": "购买框 ASIN " + "、".join(sorted(doc.selected))[:60] + " 与目标 " + asin + " 不一致"}
        if (len(doc.selected) == 1 and doc.selected == doc.detail_asins
                and not doc.needs_option and doc.text("title") and doc.box_asins == doc.selected):
            other = next(iter(doc.selected))
            if all(m == other and parent != asin for m, parent in doc.media_pairs):
                failure["_redirect_candidate"] = other
        return failure
    if doc.needs_option:
        return {"note": "未选规格，目标款的库存和配送时效无法确认"}
    if doc.detail_asins and doc.detail_asins != {asin}:
        return {"note": "详情表 ASIN " + "、".join(sorted(doc.detail_asins))[:60] + " 与目标 " + asin + " 不一致"}
    if not (doc.selected or doc.detail_asins or doc.media_pairs):
        return {"note": "页面缺少可核实的 ASIN，请复查商品规格"}
    if doc.media_pairs and {m for m, _ in doc.media_pairs} != {asin}:
        return {"note": "商品图片规格与目标 ASIN 不一致"}
    if supplement:
        captured = supplement(doc, offer_error)
    title = doc.text("title")
    visible_title = captured.get("商品标题")
    if visible_title and (not title or title.casefold() == visible_title.casefold()):
        title = visible_title
    image = next((v for v in doc.images if v and len(v) <= 1000 and re.fullmatch(
        r"https://(?:[\w-]+\.)*(?:media-amazon\.com|ssl-images-amazon\.com|images-amazon\.com)/images/I/[^\s]+", v, re.I)), "")
    if not procurement_only and (not title or not image):
        return {"note": "未读到" + ("亚马逊标题和主图" if not title and not image else "亚马逊标题" if not title else "亚马逊主图")}
    prices = set(parse_price(s) for s in doc.fields.get("price", []) if s.strip())
    prices.discard(None)
    price = next(iter(prices)) if len(prices) == 1 else None
    seller_names = set()
    fulfillment, conflict = (None, "") if offer_error else resolve_es_shipping(doc, captured.get("配送方式"), seller_names)
    fallback = False
    if not prices and not conflict and fulfillment in ("AMZ", "FBA"):
        price = _verified_price(asin, doc, captured, seller_names)
        fallback = price is not None
    stock_text = doc.text("stock") or doc.text("stock_container")
    if check_probe:
        # Some ES layouts repeat the same promise for desktop and mobile.
        # Only collapse identical, complete promises; never strip conflicting text.
        dup = re.fullmatch(r"((?:envío en|se envía en|disponible para envío en)\s+\d+(?:\s*(?:a|o|-)\s*\d+)?\s+días?\.?)(?:\s+\1)+", stock_text, re.I)
        if dup:
            stock_text = dup.group(1)
    if not stock_text and price and doc.fields.get("buy"):
        badge_text = doc.text("stock_badge")
        if _LIMITED_ES.search(badge_text):
            stock_text = badge_text
    if not stock_text and price and doc.fields.get("buy"):
        # 圣诞送达等提示也用绿色。仅认选中报价的独立库存标签，并检查拆开的否定词。
        badges = doc.fields.get("stock_badge", [])
        has_stock = any(" ".join(v.split()).strip(" .!").casefold() == "en stock" for v in badges)
        context = doc.text("visible")
        if (has_stock or doc.text("stock_badge").strip(" .!").casefold() == "en stock") and (
                pick_stock(text=context) == 1 and not re.search(r"\benvío en \d+", context, re.I)):
            stock_text = "En stock"
    dates = doc.text("date") or doc.text("delivery")
    # 库存选择器取首项，时效列表可能含二手或订阅日期。仅使用在选定框内核实过的值。
    visible = captured.get("库存信息", "")
    if visible and not _LIMITED_ES.search(stock_text) and visible.casefold() in stock_text.casefold() and pick_stock(text=visible) == pick_stock(text=stock_text):
        stock_text = visible
    if not dates:
        # 某些模板没有 deliveryBlockMessage。只接受新品框内明确标为送达的可见日期。
        options = doc.text("option").casefold()
        dates = " ".join(v for v in captured.get("时效列表信息", []) if v and
                         re.search(r"\bentrega(?: gratis| estimada| prevista| el| entre| más rápida)*\s+" +
                                   re.escape(v.casefold()) + r"(?!\w)", options))
    if log_info is not None:
        # 仅用于运行日志。发货周期不能代替库存或送达日期。
        delay = re.search(r"\b(?:envío en|se envía en|disponible para envío en)\s+(\d+)(?:\s*(?:a|o|[-–])\s*(\d+))?\s+(mes(?:es)?|semanas?)\b", stock_text, re.I)
        if delay:
            lo, hi, unit = delay.groups()
            log_info["delay"] = lo + ("～" + hi if hi else "") + (" 个月" if unit.lower().startswith("mes") else " 周")
    stock = pick_stock(text=stock_text)
    destination_refused = bool(re.search(r"\beste producto no puede enviarse a la dirección de envío que has indicado\b", dates, re.I))
    if re.search(r"\b(?:se envía|envío en|expedición)\b", dates, re.I):
        dates = " ".join(re.findall(r"\bentrega\b[^.;]*(?=\.|;|$)", dates, re.I))
    arrival = {}
    delivery = pick_delivery(raw=dates, evidence=arrival)
    if delivery is None:
        # 限定在同一新品框，只读明确的送达行，发货日、退货截止日不能替代。
        lines = re.findall(r"\bentrega(?: gratis| estimada| prevista| el| entre| más rápida)*\s+([^.;]{1,95})", doc.text("option"), re.I)
        safe = [v for v in lines if not re.search(r"envío|envía|devoluci|recogida", v, re.I)]
        if safe:
            delivery = pick_delivery(raw=" ".join(safe), evidence=arrival)
    dispatch = re.search(r"\b(?:envío en|se envía en|disponible para envío en)\s+\d+(?:\s*(?:a|o|-)\s*\d+)?\s+días?\b", stock_text, re.I)
    if dispatch and stock is None and doc.fields.get("buy") and price and dispatch.group(0) == stock_text.rstrip("."):
        stock = 1  # 有明确发货承诺，且同一报价允许购买。发货天数不能充当到货日。
    if re.search(r"\b(?:envío en|se envía en|disponible para envío en)\s+\d+(?:\s*(?:a|o|[-–])\s*\d+)?\s+(?:mes(?:es)?|semanas?)\b", stock_text or doc.text("visible"), re.I):
        if stock != 0:
            stock = None
            issue = issue or "仅显示延迟发货，库存未确认"
    if not issue:
        if stock is None:
            issue = "仅显示延迟发货，库存未确认" if dispatch else "新品库存未确认"
        elif stock and delivery is None:
            issue = "仅显示发货时间，未提供送达日期" if dispatch else "未确认新品送达日期"
        elif stock and delivery and price is None:
            issue = "新品报价含多个金额" if prices else "未读到新品采购价"
    if not doc.fields.get("price") and not doc.fields.get("stock") and not doc.fields.get("delivery") and issue:
        fulfillment = None
    if conflict:
        issue = conflict
    result = dict(title=title, image=image, price=price, stock=stock, delivery=delivery, fulfillment=fulfillment)
    limited = _LIMITED_ES.search(stock_text)
    if limited and stock == 0:
        result["remaining"] = int(limited.group(1))
    if issue:
        result["issue"] = issue
    plugin_price = parse_price(captured.get("价格"))
    shipping_code = fulfillment
    if fulfillment in ("AMZ", "FBA") and len(seller_names) == 1:
        shipping_code = "AMZ" if "amazon" in seller_names else "FBA"
    result["evidence"] = dict(arrival, fulfillment=shipping_code, shipper=doc.text("ship_row")[:140],
                              stockText=stock_text[:140], pluginPrice=plugin_price,
                              priceSource=("plugin" if fallback else "buybox") if price else None)
    if not arrival and dates:
        result["evidence"]["arrival"] = dates[:180]
    if check_probe:
        ev = result["evidence"]
        ev["probe"] = "WT30"
        ev["buy"] = bool(doc.fields.get("buy"))
        ev["box"] = ("no_offer" if doc.no_featured else "other" if offer_error and doc.has_other else
                     "ambiguous" if offer_error else "selected" if ev["buy"] else
                     "partial" if doc.box_seen or any(doc.offers) else "missing")
        if not offer_error and destination_refused:
            ev["arrival"] = "Este producto no puede enviarse a la dirección de envío que has indicado."
            ev.pop("arrivalDate",None)
            ev.pop("deliveryDays",None)
            result.update(fulfillment=None,delivery=None,issue="当前报价无法配送至葡萄牙")
        elif not offer_error and stock is None and re.search(r"\b(?:envío en|se envía en|disponible para envío en)\s+[1-9]\d*(?:\s*(?:a|o|[-–])\s*\d+)?\s+(?:mes(?:es)?|semanas?)\b", stock_text, re.I):
            ev["windowDays"] = delivery_window.get()
            result["issue"] = "延迟数周或数月发货"
        elif issue == "新品库存未确认" and price is None and delivery is None and not stock_text:
            result["issue"] = {"missing":"未加载购买框","partial":"购买框未返回报价信息","selected":"购买框字段未识别"}.get(ev["box"],issue)
        elif issue=="未读到新品采购价" and plugin_price:
            result["issue"]="插件价格未通过报价核验"
    if fallback:
        result["warning"] = "采购价由卖家精灵补齐"
    elif plugin_price and price and plugin_price != price:
        result["warning"] = "卖家精灵价格与新品报价不同，采用亚马逊新品价"
    return result


def parse_price(raw):
    """只接受单一金额，避免把两个价格或分期数拼成一个数。"""
    s = str(raw or "").replace("€", "").replace("EUR", "").strip()
    s = re.sub(r"(?<=\d)[ \u202f\u00a0](?=\d{3}(?:[ ,.\u202f\u00a0]|$))", "", s)
    if not re.fullmatch(r"(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{1,2})?", s):
        return None
    if re.search(r"[.,]\d{1,2}$", s):
        p = max(s.rfind(","), s.rfind("."))
        value = re.sub("[.,]", "", s[:p]) + "." + s[p+1:]
    else:
        value = re.sub("[.,]", "", s)
    n = float(value)
    return n if 0.01 <= n < 100000000 else None


# CDNEXT 以余量警告为准，无固定件数阈值。仅对所选报价的库存区域使用。
_LIMITED_ES = re.compile(
    r"\b(?:s[oó]lo\s+|tan\s+s[oó]lo\s+)?queda(?:n|\s*\(\s*n\s*\))?\s*"
    r"([1-9]\d{0,5})\b(?=\s*(?:en stock|unidades?\b|disponibles?\b|[.!,(]|$))", re.I)


def pick_stock(html=None, text=None):
    t = " ".join(str(text if text is not None else html or "").lower().split())
    if re.search(r"\b(?:no (?:está )?disponible para (?:envío|entrega|recogida)|no se envía a|no se puede enviar)\b", t):
        return None
    if re.search(r"\b(?:no (?:está |hay )?en stock|queda(?:n|\s*\(\s*n\s*\))?\s+0|0 unidades)\b", t):
        return None if re.search(r"\b(?:quedan? [1-9]|[1-9]\d* unidades)\b", t) else 0
    if re.search(r"\b(?:en stock|in stock|em stock)\b", t) and re.search(r"\b(?:no (?:está )?disponible|agotad[oa]|sin stock|unavailable|out of stock|no hay stock)\b", t):
        return None
    if re.search(r"\b(?:out of stock|unavailable|no (?:está )?disponible|agotad[oa]|indisponible|non disponible|non disponibile|esaurito|esgotado|indisponível|sin stock|rupture de stock|no hay stock)\b", t):
        return 0
    if re.search(r"\b(?:disponible (?:a partir|en \d+|para envío)|se envía en)\b", t):
        return None
    if re.search(r"\b(?:meses|months|temporalmente|temporarily|reserva|pre-order|no queda|no quedan|not in stock)\b", t):
        return None
    if _LIMITED_ES.search(t):
        return 0
    if re.search(r"\b(?:en stock|in stock|disponible|auf lager|disponibile|em stock|disponível)\b", t):
        return 1
    return None


def pick_delivery(raw=None, html=None, window_days=None, evidence=None):
    """同一配送区间取最晚日。日期不明或矛盾时留待复盘。"""
    values = raw if raw is not None else html
    if not values:
        return None
    today = business_date.get() or date.today()
    window = delivery_window.get() if window_days is None else int(window_days)
    def verdict(days):
        if evidence is not None:
            evidence.update(arrival=text[:180], arrivalDate=(today + timedelta(days=days)).isoformat(),
                            deliveryDays=days, windowDays=window)
        return int(days <= window)
    for text in values if isinstance(values, (tuple, list)) else [values]:
        text = " ".join(str(text or "").lower().split())
        matches = list(_DATE_RE.finditer(text))
        dates = []
        for m in matches:
            month = _MONTHS.get(m.group(2))
            if not month:
                continue
            year = re.match(r"\.?\s*(?:de\s+)?(20\d\d)\b", text[m.end():])
            y = int(year.group(1)) if year else today.year
            if not year and month < today.month and today.month-month >= 9:
                y += 1
            try:
                day = date(y, month, int(m.group(1)))
            except ValueError:
                return None
            delta = (day - today).days
            if delta < 0 or delta > 366:
                return None
            dates.append(delta)
        if dates:
            return verdict(max(dates))
        if re.search(r"\bpasado mañana\b", text):
            return verdict(2)
        text = re.sub(r"\b(?:por|de) la mañana\b", "", text)
        if re.search(r"\b(hoy|today|hoje)\b", text):
            return verdict(0)
        if re.search(r"\b(mañana|tomorrow|amanhã)\b", text):
            return verdict(1)
    return None


_MONTHS = {
    "enero": 1, "ene": 1, "febrero": 2, "feb": 2, "marzo": 3, "mar": 3,
    "abril": 4, "abr": 4, "mayo": 5, "may": 5, "junio": 6, "jun": 6,
    "julio": 7, "jul": 7, "agosto": 8, "ago": 8,
    "septiembre": 9, "setiembre": 9, "sep": 9, "sept": 9,
    "octubre": 10, "oct": 10, "noviembre": 11, "nov": 11, "diciembre": 12, "dic": 12,
    "january": 1, "jan": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8, "september": 9,
    "october": 10, "november": 11, "december": 12,
    "janeiro": 1, "fevereiro": 2, "março": 3, "maio": 5, "junho": 6,
    "julho": 7, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}

_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})(?:er|st|nd|rd|th|º|ª)?\s*(?:de\s+)?"
    r"([a-záéíóúñçãõàâêôü]+)",
    re.I,
)

def _stable_redirect(asin, first, latest):
    # 地址仍为原款时，必须两次看到相同的异款购买框和商品详情。
    if first.get("note") != latest.get("note") or first.get("_redirect_candidate") == asin:
        return ""
    return latest.get("_redirect_candidate", "") if first.get("_redirect_candidate") == latest.get("_redirect_candidate") else ""


def receipt(row, detail):
    price = stock = delivery = code = None
    issue = warning = note = ""
    if detail:
        issue, warning = detail.get("issue", ""), detail.get("warning", "")
        if detail.get("stop"):
            if detail["stop"].startswith(("页面打不开", "未读取到配送地", "浏览器没有返回")):
                detail = {"note": detail["stop"]}
            else:
                raise ValueError(detail["stop"])
        code = detail.get("fulfillment")
        note = detail.get("note", "")
        price, stock, delivery = (detail.get(k) for k in ("price", "stock", "delivery"))
    bad_page = bool(note)
    raw_stock = (detail.get("evidence") or {}).get("stockText") or ""
    if not note and stock is None and issue in ("", "新品库存未确认") and re.match(r"^agotad[oa] temporalmente(?:[.!]|$)", raw_stock.strip(), re.I) and not re.search(r"en stock (?:ahora|hoy)",raw_stock,re.I):
        stock, issue = 0, ""
    unavailable = stock == 0 or (stock == 1 and delivery == 0)
    if not note and unavailable and issue == "未确认 Amazon 发货" and (detail.get("remaining") or (detail.get("evidence") or {}).get("arrivalDate")):
        issue = ""
    third = not note and not unavailable and code in ("FBM","MFN","FOREIGN")
    if not third:
        note = note or issue or ("" if unavailable or code in ("AMZ","FBA") else "未确认 Amazon 发货")
    if not note and not third:
        if stock not in (0, 1):
            note = "库存信息无法确认"
        elif stock == 1 and delivery not in (0, 1):
            note = "未能确认配送日期"
        elif stock == 1 and delivery == 1 and (price is None or not 0.01 <= price < 100000000):
            note = "采购价格无法确认"
    item = dict(id=row["id"], asin=row["asin"], attempt=row["attempt"], receipt=uuid.uuid4().hex,
                price=price, stock=stock, delivery=delivery, ok=not note, note=note, amazonDispatch=code in ("AMZ","FBA"), thirdParty=third)
    item.update(site="ES", ship_to="PT", currency="EUR")
    if detail and not bad_page:
        evidence = detail.get("evidence") or {}
        if evidence:
            evidence.setdefault("reads", 1)
            item["evidence"] = evidence
            source = {"plugin": "卖家精灵", "buybox": "新品框"}.get(evidence.get("priceSource"))
            trace = [evidence.get("fulfillment"), "{} €{:.2f}".format(source, price) if source and price else "",
                     evidence.get("arrivalDate"), warning]
            warning = " · ".join(filter(None, trace))
        item.update(title=detail.get("title"), image=detail.get("image"), remaining=detail.get("remaining"))
        # 拒送和低库存可同时成立，保留两项证据，不能按页面读取失败重试。
        refused = note == "当前报价无法配送至葡萄牙" and evidence.get("probe") == "WT30" and delivery is None
        if refused:
            warning = " · ".join(filter(None, (note, "仅剩 {} 件".format(detail["remaining"]) if detail.get("remaining") else "", warning)))
        if not third and (refused or (not unavailable and None in (stock, price, delivery))):
            item["missingPurchase"] = True
    if item.get("missingPurchase"):
        ev = item.get("evidence") or {}
        if note != "当前报价无法配送至葡萄牙" and delivery == 0 and ev.get("arrivalDate") and (ev.get("deliveryDays") or 0) > (ev.get("windowDays") or 0) > 0:
            item["note"] = "配送超期，库存未确认" if stock is None else note
        elif note not in ("无推荐报价，请查看其他购买选项",) and not any(v is not None for v in (stock, price, delivery)) and not ev.get("stockText"):
            item["note"] = note or "未获取价格、库存和送达日期"
    if note == "亚马逊未找到该商品页，请核对 ASIN":
        item["missingPage"] = True
    elif note.startswith("已确认 ASIN 跳转至 "):
        item["redirectAsin"] = note.split()[-1]
    return item
