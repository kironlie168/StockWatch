import re,json,urllib.parse,france
from html.parser import HTMLParser
plain = france.plain
PURPOSE = "amazon-fr-v1"


# Same main-product and offer isolation as the Worten collector. Locale logic below is FR only.
_OTHER_OFFER = re.compile(
    r"^(?:used(?:_|buy|only|accordion|offer|price)|renewed(?:_|buy|accordion)|snsAccordion|subscriptionPrice|subscribeAndSave)",
    re.I,
)


_FR_DAY = (
    r"(?:(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)\s+)?"
    r"\d{1,2}(?:er)?\s+(?:janvier|fevrier|mars|avril|mai|juin|juillet|aout|"
    r"septembre|octobre|novembre|decembre)\b"
)
_ARRIVAL = re.compile(
    r"\b(?:livraison|livre[e]?)\s+(?:(?:gratuite|estimee|prevue|acceleree|"
    r"la plus rapide|le|pour|entre|du|demain|aujourd'hui)\s+)*"
    r"(?:(?:\d{1,2}(?:er)?|" + _FR_DAY + r")\s*(?:-|–|au|et)\s*(?:le )?)?"
    r"(" + _FR_DAY + r")"
)
_DISPATCH = re.compile(
    r"(?:expedie (?:sous|dans)|expedition sous|disponible pour expedition sous) "
    r"[1-9]\d?(?: (?:a|ou|-) [1-9]\d?)? jours?(?: ouvres?)?\.?"
)


def visible_arrival(lines):
    # 送达区间按最后一天判断。
    text = re.sub(r"[:,]+", " ", plain(" ".join(lines)))
    return " ".join(_ARRIVAL.findall(" ".join(text.split())))


def offer_stock(doc, price, for_check=False):
    # 库存节点优先。购买框中的礼品包装、自提、配送等也会出现 indisponible。
    raw = doc.text("stock") or doc.text("stock_container")
    badge = not raw
    if badge:
        raw = doc.text("stock_badge")
    stock = france.stock(raw)
    # 只在库存提示内部合并分散的文字，余量和缺货警告优先。
    warning = re.search(
        r"\b(?:(?:il ne reste |plus que )[^.]{0,45}(?:exemplaires?|en stock|unites?)|"
        r"rupture de stock|indisponible|(?:pas|plus|non) (?:en stock|disponible))\b",
        plain(raw),
    )
    if warning:
        return raw, False
    can_buy = doc.fields.get("buy") and price and doc.fields.get("visible")
    if badge:
        if can_buy and plain(raw).strip(" .!") == "en stock":
            return raw, True
        return raw, None
    dispatch = _DISPATCH.fullmatch(plain(raw))
    if stock and re.search(r"\b(?:expedi\w*|disponible (?:sous|dans|a partir))\b", plain(raw)) and "en stock" not in plain(raw):
        stock = None
    if stock is not None and not dispatch:
        return raw, stock
    if not can_buy:
        return raw, None
    # 发货承诺只辅助判断可购买，送达日期另行核实。
    # 仅匹配主报价的短期发货承诺；仍须单独核验到货日。
    if dispatch or (for_check and re.fullmatch(
        r"(disponible pour expedition d['’]ici 1 a 2 jours\.?)(?: \1)?", plain(raw)
    )):
        return raw, True
    return raw, None


def read_shipper(doc, for_check=False):
    # 仅解析当前报价的发货行，不根据卖家、Prime、包装或退货信息推断。
    labels = r"(?:expedie par|expediteur(?:\s*/\s*vendeur)?|vendu et expedie par|expedie et vendu par)"
    boundary = r"(?:vendu par|vendeur|retours?|emballage|options cadeaux?|paiement|livraison|expediteur|expedie par)"
    if for_check:
        boundary += r"|(?:plans? d['’]assurance|etat)$"
    values = set()
    lines = doc.fields.get("visible", []) or doc.fields.get("ship_row", [])
    tokens = [" ".join(x.split()).strip(" :") for x in lines if x.strip(" \n\t:")]
    for i, text in enumerate(tokens):
        # 两个标签可能被换行或多个 span 拆开。
        line = plain(text)
        if line in ("expediteur /", "expediteur", "expedie par"):
            tail = plain(" ".join(tokens[i+1:i+3]))
            if line == "expediteur" and tail.startswith("/"):
                if tail == "/ vendeur":
                    i += 2
                elif plain(tokens[i+1]) == "/ vendeur":
                    i += 1
                else:
                    return ""
                line = "expediteur / vendeur"
            if line == "expediteur /" and tail.startswith("vendeur "):
                i += 1
                line = "expediteur / vendeur"
        if re.fullmatch(labels, line):
            if i+1 >= len(tokens):
                return ""
            value = tokens[i+1]
            end = i+2
            if re.fullmatch(boundary, plain(value)):
                return ""
            # Only a joint shipper/seller label binds a merchant link to fulfillment.
            if for_check and line in ("expediteur / vendeur", "vendu et expedie par", "expedie et vendu par"):
                value = doc.merchant_name(i + 1, value)
        else:
            match = re.fullmatch(labels + r"\s*:?\s+(.+)", line)
            if not match:
                continue
            value = text[match.start(1):]
            end = i+1
        # Amazon 和地区后缀可能分属两个节点。不能只读取前半段放行。
        if for_check and end < len(tokens) and re.fullmatch(r"[\U0001F1E6-\U0001F1FF]{2}|[®™©]", tokens[end]):
            value += " " + tokens[end]
            end += 1
        if end < len(tokens) and not re.match("(?:" + boundary + r")\b|expedition\b|entrega\b|indisponible\b", plain(tokens[end])):
            if plain(value) != "amazon" or not re.fullmatch(
                r"(?:[A-Z]{2}|EU S\.?à?\.?r\.?l\.?|\.[a-z]{2,3}|Japan|Global Store(?: [A-Z]{2})?)",
                tokens[end], re.I,
            ):
                return ""
            value += " " + tokens[end]
        values.add(value)
    if values and all(france.amazon_shipper(v) is True for v in values):
        return "Amazon"
    return values.pop() if len(values) == 1 else ""


class Detail(HTMLParser):
    """只取详情页主商品，排除推荐区、脚本、旧价和隐藏模板。"""

    void = set(
        "area base br col embed hr img input link meta param source track wbr".split()
    )

    def __init__(self):
        super().__init__()
        self.product_asin = ""
        self.stack = []
        self.fields = {}
        self.offers = {}
        self.has_other = False
        self.offer_notice = ""
        self.no_featured = False
        self.images = []
        self.selected = set()
        self.redirect_forms = set()
        self.canonicals = set()
        self.challenge = False
        self.media_pairs = set()
        self.needs_option = False
        self.lang = ""
        self.detail_asins = set()
        self.detail_key = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.lang = a.get("lang") or ""
        key = a.get("id") or ""
        # Hidden forms are never purchase evidence. Only corroborate a changed URL.
        if tag == "input" and key == "ASIN" and a.get("name") == "ASIN" and a.get("type") == "hidden":
            self.redirect_forms.add((a.get("value") or "").strip().upper())
        if tag == "link" and a.get("rel") == "canonical" and any(t[0]=="head" for t in self.stack):
            match = re.fullmatch(r"https://(?:www[.])?amazon[.]fr/(?:[^/?#]+/)?dp/([A-Z0-9]{10})/?", a.get("href") or "")
            self.canonicals.add(match[1] if match else "")
        classes = (a.get("class") or "").split()
        parent = self.stack[-1][1] if self.stack else ""
        offer = self.stack[-1][2] if self.stack else ""
        if key == "captchacharacters" or "validateCaptcha" in (a.get("action") or ""):
            self.challenge = True
        if (
            parent == "hidden"
            or tag in ("script", "style", "template", "noscript")
            or "aok-hidden" in classes
            or "a-hidden" in classes
            or "a-text-price" in classes
            or "hidden" in a
            or re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", a.get("style") or "", re.I)
            or key.startswith(
                (
                    "seller-sprite",
                    "sellersprite",
                    "olpLinkWidget",
                    "aod-ingress",
                    "similarities",
                    "sp_detail",
                )
            )
        ):
            field = "hidden"
        elif _OTHER_OFFER.match(key):
            self.has_other = True
            field = "hidden"
        else:
            field = parent
            if key.startswith("newAccordionRow") or (
                not offer and key == "qualifiedBuybox"
            ):
                # 同名节点也要隔离，避免混用两家卖家的价格和到货日。
                offer = len(self.offers) + 1
                self.offers[offer] = {"active": "a-accordion-active" in classes}
            if key in ("buybox-see-all-buying-choices", "buybox-see-all-buying-choices-announce",
                       "buybox-see-all-buying-choices_feature_div", "outOfStock", "availability_feature_div"):
                field = "notice"
            if key == "fod-cx-message-with-learn-more":
                field = "featured"
            elif offer and tag == "div" and "a-spacing-base" in classes and not field:
                field = "option"
            if "unselectedDims" in classes:
                self.needs_option = True
            if key == "ASIN" and a.get("value"):
                self.selected.add(a["value"].strip().upper())
            if tag == "th" and "prodDetSectionEntry" in classes:
                self.detail_key = ""
                field = "detail_key"
            elif (
                tag == "td"
                and "prodDetAttrValue" in classes
                and self.detail_key == "ASIN"
            ):
                field = "detail_asin"
            elif key == "productTitle":
                field = "title"
            elif key in (
                "glow-ingress-line2",
                "contextualIngressPtLabel_deliveryShortLine",
            ):
                field = "ship"
            elif (
                key
                in ("landingImage", "imgBlkFront", "ebooksImgBlkFront", "main-image")
                and tag == "img"
            ):
                self.images.extend([a.get("data-old-hires"), a.get("src")])
                try:
                    urls = json.loads(a.get("data-a-dynamic-image") or "{}")
                    if isinstance(urls, dict):
                        self.images.extend(urls.keys())
                except ValueError:
                    pass
            elif key in ("fulfillerInfoFeature_feature_div", "tabular-buybox") or a.get("data-feature-name") in ("shipsFrom", "shipsFromSoldBy"):
                field = "ship_row"
            elif key in ("availability", "availabilityInsideBuyBox"):
                field = "stock"
            elif key == "availabilityInsideBuyBox_feature_div":
                field = "stock_container"
            elif offer and field in ("", "option") and "a-color-success" in classes:
                field = "stock_badge"
            elif key in (
                "deliveryBlockMessage",
                "ddmDeliveryMessage",
                "fast-track",
            ) or key.startswith("mir-layout-DELIVERY_BLOCK"):
                field = "delivery"
            elif key in (
                "corePrice_feature_div",
                "corePriceDisplay_desktop_feature_div",
            ):
                field = "prices"
            elif key in ("priceblock_ourprice", "priceblock_dealprice") or (
                parent == "prices" and "a-offscreen" in classes
            ):
                field = "price"
            if offer and tag == "a" and a.get("href", "").startswith("/gp/help/seller/at-a-glance.html"):
                field = "merchant_link"
                self.offers[offer]["merchant_href"] = a["href"]
            if a.get("data-csa-c-delivery-time") and (field == "delivery" or offer):
                self.offers.setdefault(offer, {}).setdefault("date", []).append(
                    a["data-csa-c-delivery-time"]
                )
            if (
                key == "add-to-cart-button"
                and "disabled" not in a
                and a.get("aria-disabled") != "true"
            ):
                self.offers.setdefault(offer, {})["buy"] = True
        if tag not in self.void:
            self.stack.append((tag, field, offer))

    def handle_data(self, data):
        if not self.stack:
            return
        tag, field, offer = self.stack[-1]
        if offer and field not in ("hidden", "price", "prices") and data.strip():
            if field == "merchant_link":
                group = self.offers[offer]
                group.setdefault("merchant_links", {})[len(group.get("visible", []))] = group["merchant_href"]
            self.offers[offer].setdefault("visible", []).append(data.strip())
        # 图片模块明确给出媒体 ASIN 和父 ASIN 的配对。推荐区和其它脚本不能证明归属。
        if tag == "script" and "ImageBlockBTF" in data:
            self.media_pairs.update(
                re.findall(
                    r'"mediaAsin"\s*:\s*"([A-Z0-9]{10})"\s*,\s*"parentAsin"\s*:\s*"([A-Z0-9]{10})"',
                    data,
                )
            )
        if field == "detail_key":
            self.detail_key += data.strip().upper()
        if field == "detail_asin" and re.fullmatch("[A-Z0-9]{10}", data.strip()):
            self.detail_asins.add(data.strip())
        if field in ("notice", "stock", "stock_container", "featured") or (tag in ("a", "button") and not offer and field != "hidden"):
            value = plain(data).strip(" .!")
            if value in ("voir toutes les offres", "voir les offres", "voir les options d'achat"):
                self.offer_notice = "无主报价 · 仅显示其他购买选项"
            if field in ("notice", "stock", "stock_container") and (
                value in ("actuellement indisponible", "temporairement en rupture de stock", "rupture de stock")
                or value.startswith("nous ne savons pas quand cet article sera de nouveau approvisionne")
            ):
                self.offer_notice = "明确缺货 · 暂无供货"
        if field == "featured" and re.search(
            r"pas d.offre en vedette|aucune offre en vedette|offre en vedette indisponible",
            plain(data),
        ):
            self.no_featured = True
        if field in ("title", "ship"):
            self.fields.setdefault(field, []).append(data)
        elif field in ("ship_row", "stock", "stock_container", "stock_badge", "price", "delivery", "option"):
            self.offers.setdefault(offer, {}).setdefault(field, []).append(data)

    def handle_endtag(self, tag):
        for n in range(len(self.stack) - 1, -1, -1):
            if self.stack[n][0] == tag:
                del self.stack[n:]
                return

    def merchant_name(self, index, name):
        # Some names contain reserved words (Stock, Vendeur) or shipping notes.
        # For those, send the actual seller ID rather than inventing a shorter name.
        cleaned = name.strip(" 🥇🏆✅⚡\ufe0f")
        if "amazon" in plain(name) or france.amazon_shipper(cleaned) is not None:
            return name
        if re.search(r"\b(?:inconnu|indisponible|chargement|non precise|non renseigne|non disponible|details)\b", plain(name)):
            return name
        href = self.fields.get("merchant_links", {}).get(index, "")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
        ids = query.get("seller", [])
        if (len(ids) == 1 and re.fullmatch(r"A[A-Z0-9]{9,15}", ids[0])
                and query.get("asin") == [self.product_asin]
                and re.search(r"[a-z]", plain(name))):
            return "Seller " + ids[0]
        return name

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
        elif self.offer_notice and not self.offers.get("", {}).get("buy"):
            return self.offer_notice
        elif self.has_other:
            return "未确认新品报价，已排除二手或订阅选项"
        else:
            chosen = self.offers.get("", {})
        self.fields.update(chosen)
        return ""


def parse_price(raw):
    """只接受单一金额，避免把两个价格或分期数拼成一个数。"""
    s = str(raw or "").replace("€", "").replace("EUR", "").strip()
    s = re.sub(r"(?<=\d)[ \u202f\u00a0](?=\d{3}(?:[ ,.\u202f\u00a0]|$))", "", s)
    if not re.fullmatch(r"(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{1,2})?", s):
        return None
    if re.search(r"[.,]\d{1,2}$", s):
        p = max(s.rfind(","), s.rfind("."))
        value = re.sub("[.,]", "", s[:p]) + "." + s[p + 1 :]
    else:
        value = re.sub("[.,]", "", s)
    n = float(value)
    return n if 0.01 <= n < 100000 else None


def parse_detail(
    asin, url, html, page_title="", today=None, days=5, *, for_check=False
):
    u = urllib.parse.urlsplit(str(url or ""))
    if u.scheme != "https" or u.netloc not in ("www.amazon.fr", "amazon.fr"):
        return dict(error="站点不符，请使用 Amazon.fr", stop=True)
    # "Connexion USB" and "vérification" are ordinary French product terms.
    if re.fullmatch(
        r"(?:amazon(?:\.fr)?\s*[-:|–]?\s*)?"
        r"(?:captcha|robot check|verification(?: en deux etapes| de securite)?|"
        r"connexion|se connecter|sign[ -]?in|two-step verification)"
        r"(?:\s*(?:[-:|–]|a|to)?\s*amazon(?:\.fr)?)?", plain(page_title)
    ) or re.search(r"/(?:ap/|errors/)", u.path):
        return dict(error="登录或验证页，请人工检查浏览器", stop=True)
    landing = re.fullmatch(r"/(?:[^/]+/)?(?:dp|gp/product)/([A-Z0-9]{10})(?:/ref=[^/]*)?/?", u.path)
    if not re.fullmatch(r"[A-Z0-9]{10}", asin) or not landing:
        return dict(error="实际页面与目标 ASIN 不一致")
    doc = Detail()
    doc.feed(str(html or ""))
    doc.close()
    if doc.challenge:
        return dict(error="需要人工验证，请检查浏览器", stop=True)
    target = landing.group(1)
    if target != asin:
        # Verify the landing product itself. Ignore recommendation links and query parameters.
        media = {a for a, _ in doc.media_pairs}
        corroborated = for_check and doc.redirect_forms == doc.canonicals == media == {target}
        if (doc.text("title") and not doc.needs_option
                and (doc.selected or doc.detail_asins or corroborated)
                and all(not ids or ids == {target} for ids in
                        (doc.selected, doc.detail_asins, media, doc.canonicals, doc.redirect_forms))):
            return dict(error="亚马逊 ASIN 跳转 · " + asin + " → " + target,
                        asinRedirect=True, observed=target, url="https://www.amazon.fr/dp/" + target)
        return dict(error="实际页面与目标 ASIN 不一致")
    if (not doc.text("title")
            and re.fullmatch(r"/(?:dp|gp/product)/" + asin + "/?", u.path)
            and re.fullmatch(r"(?:amazon\.fr\s*[:|-]?\s*)?(?:404\s*[-:]?\s*)?"
                             r"(?:page introuvable|page non trouvee|page not found)"
                             r"(?:\s*[-|:]\s*amazon\.fr)?", plain(page_title).strip())):
        return dict(error="法国站商品页不存在", pageMissing=True, observed=asin, url=url)
    if not doc.text("title") and not doc.text("ship"):
        return dict(error="未读到法国站商品页", read_failed=True)
    if not for_check and not doc.text("title"):
        return dict(error="商品标题未加载，可重试", read_failed=True)
    if doc.lang and doc.lang.lower().split("-")[0] != "fr":
        return dict(error="请将 Amazon.fr 页面语言切换至法语", stop=True)
    ship = plain(doc.text("ship"))
    if not ship or not re.search(r"\b(?:france|\d{5})\b", ship):
        return dict(error="未确认法国配送地，请检查收货地址", stop=True)
    if re.search(
        r"\b(?:espagne|spain|portugal|allemagne|belgique|royaume.uni|italie|chine|luxembourg|pays.bas|suisse)\b",
        ship,
    ):
        return dict(error="配送地不是法国，请检查法国站收货地点", stop=True)
    signals = [doc.selected, doc.detail_asins, {a for a, _ in doc.media_pairs}]
    # Amazon.fr may select a different variation without changing the address bar.
    if (for_check and doc.text("title") and not doc.needs_option
            and len(doc.selected) == 1 and signals[2] == doc.selected
            and (not doc.detail_asins or doc.detail_asins == doc.selected)):
        selected = next(iter(doc.selected))
        if selected != asin and re.fullmatch("[A-Z0-9]{10}", selected):
            return dict(error="亚马逊选中规格变化 · " + asin + " → " + selected,
                        asinRedirect=True, observed=selected, selectedAsin=selected,
                        mediaAsin=selected, url="https://www.amazon.fr" + u.path)
    if not any(signals) or any(s and s != {asin} for s in signals) or doc.needs_option:
        return dict(error="未能确认选中规格，或商品 ASIN 不一致")
    title = doc.text("title")
    image = next(
        (
            v
            for v in doc.images
            if v
            and len(v) <= 700
            and re.fullmatch(
                r"https://(?:m\.media-amazon\.com|images[^./]*\.ssl-images-amazon\.com)/images/I/[^\s]+",
                v,
                re.I,
            )
        ),
        "",
    )
    doc.product_asin = asin
    issue = doc.choose_offer()
    if not issue and doc.offer_notice and not doc.fields.get("buy") and not doc.fields.get("price") and not read_shipper(doc):
        issue = doc.offer_notice
    if issue and not for_check:
        return dict(error=issue, observed=asin, url=url, thirdParty=False, shipper="")
    prices = {parse_price(v) for v in doc.fields.get("price", []) if v.strip()} - {None}
    price = next(iter(prices)) if len(prices) == 1 else None
    if issue:
        price = None
    shipper = "" if issue else read_shipper(doc, for_check)
    if for_check and shipper:
        # 仅清理第三方名称两端的国旗和商标。不得将修饰过的 Amazon 放行为自营配送。
        cleaned = re.sub(r"^(?:[\U0001F1E6-\U0001F1FF]{2}\s*)+|(?:\s*(?:[\U0001F1E6-\U0001F1FF]{2}|[®™©]))+$", "", shipper).strip(" 🥇🏆✅⚡\ufe0f")
        if cleaned != shipper and "amazon" not in plain(cleaned) and france.amazon_shipper(cleaned) is False:
            shipper = cleaned
    ships_amazon = france.amazon_shipper(shipper)
    if for_check and not issue and ships_amazon is not False:
        availability = plain(doc.text("stock") or doc.text("stock_container"))
        if re.match(r"^(?:(?:cet article est |actuellement )?(?:disponible )?en pre[- ]?commande|pre[- ]?commandez|pre[- ]?commander|cet article paraitra le)\b", availability) or any(
            re.fullmatch(r"pre[- ]?commander(?: maintenant)?", plain(text))
            for text in doc.fields.get("visible", [])
        ):
            return dict(observed=asin, url=url, price=price, missing="明确缺货 · 预售未到货")
        if (ships_amazon is None and re.match(r"^(?:temporairement en rupture de stock|rupture de stock|actuellement indisponible)\b", availability)
                or re.match(r"^(?:pas|plus|non) en stock\b", availability)):
            return dict(observed=asin, url=url, price=price, missing="明确缺货 · 暂无供货")
    if ships_amazon is not True:
        problem = issue or ("非 Amazon 发货 · " + shipper if ships_amazon is False else "未确认 Amazon 发货方")
        return dict(
            observed=asin, url="https://www.amazon.fr" + u.path,
            shipper=shipper, thirdParty=ships_amazon is False,
            **({"missing": problem, "price": price} if for_check else {"error": problem}),
        )
    if not for_check and (not title or not image):
        return dict(error="缺少亚马逊标题或主图")
    raw_stock, stock = offer_stock(doc, price, for_check)
    # Long dispatch ranges are never evidence of ready stock or a delivery date.
    if re.search(r"\bexpedie sous \d+(?: (?:a|ou|-) \d+)? (?:mois|semaines?)\b",
                 plain(raw_stock or " ".join(doc.fields.get("visible", [])))):
        problem = "延迟发货 · 按周或月发货"
        return dict(observed=asin, url=url, shipper=shipper,
                    **({"missing": problem, "price": price} if for_check else {"error": problem}))
    if stock is None and not for_check:
        return dict(error="未确认新品库存" if raw_stock else "购买框缺少库存信息")
    arrival = doc.text("date") or doc.text("delivery")
    if "expedi" in plain(arrival):
        arrival = visible_arrival([arrival])
    delivery = france.delivery(arrival, days, today)
    if delivery is None:
        fallback = visible_arrival(doc.fields.get("visible", []))
        if fallback:
            arrival = fallback
            delivery = france.delivery(arrival, days, today)
    if for_check and stock is None and len(prices) <= 1 and delivery is False:
        # 超期足以拒绝补货。保留 empty，避免把未知库存计入有货统计。
        return dict(observed=asin, title=title[:1200], image=image, price=price,
                    missing=f"延迟发货 · 配送超过 {days} 天 · {arrival[:120]}")
    if for_check and (issue or price is None or stock is None or delivery is None):
        missing = [
            label
            for label, value in (("价格", price), ("库存", stock), ("时效", delivery))
            if value is None
        ]
        return dict(
            observed=asin,
            title=title[:1200],
            image=image,
            price=price,
            missing=("明确缺货 · 暂无供货" if stock is False and re.search(
                r"indisponible|rupture de stock|(?:pas|plus|non) en stock", plain(raw_stock))
                else "库存不足 · 仅剩少量" if stock is False and re.search(r"reste|plus que", plain(raw_stock))
                else "时效未获取 · 页面仅显示免运费" if missing == ["时效"] and
                     "livraison gratuite en france metropolitaine" in plain(arrival)
                else "多个新品价格，无法确认主报价" if len(prices) > 1
                else "、".join(missing) + "未获取"),
        )
    if stock and price is None:
        return dict(error="新品价格缺失或有多个不同金额")
    if stock and delivery is None:
        return dict(error="无法确认法国站到货日期")
    return dict(
        url="https://www.amazon.fr" + u.path,
        observed=asin,
        title=title[:1200],
        image=image,
        price=price,
        stock=stock,
        delivery=delivery,
        stockText=raw_stock[:140],
        shipper=shipper,
        arrival=arrival[:180],
    )
