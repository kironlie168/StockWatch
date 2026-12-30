import re,urllib.parse,amazon_fr
from decimal import Decimal
def evidence(task, url, observed_asin, stock, delivery, price=None, note=""):
    u = urllib.parse.urlsplit(url)
    ok = (
        u.scheme == "https"
        and u.hostname in ("amazon.fr", "www.amazon.fr")
        and re.search(
            r"/(?:dp|gp/product)/" + re.escape(task["asin"]) + r"(?:/|$)", u.path
        )
        and observed_asin == task["asin"]
    )
    # Observed prices may be shown even if stock or delivery fails.
    s = re.sub(r"[\s€]", "", str(price)).replace(",", ".")
    observed_price = s if re.fullmatch(r"\d{1,6}(?:\.\d{1,2})?", s) and Decimal(s) > 0 else None
    if not ok:
        result = "error"
        note = "页面或选中规格 ASIN 不匹配"
    elif stock is False:
        result = "empty"
    elif stock is not True:
        result = "error"
        note = note or "库存未知"
    elif delivery is False:
        result = "late"
    elif delivery is not True:
        result = "error"
        note = note or "配送未知"
    else:
        if observed_price:
            result = "ok"
        else:
            result = "error"
            note = "采购价无效"
    return dict(
        id=task["id"],
        asin=task["asin"],
        lease=task["lease"],
        result=result,
        price=observed_price if result != "error" else None,
        note=note[:500],
    )


def inspect_page(task, url, html, title, today=None):
    if not url or url.startswith(("chrome-error:", "about:blank")):
        return dict(id=task["id"], asin=task["asin"], lease=task["lease"],
                    result="error", price=None, note="浏览器未能打开商品页"), False
    data = amazon_fr.parse_detail(
        task["asin"],
        url,
        html,
        title,
        today=today,
        days=task["deliveryDays"],
        for_check=True,
    )
    if data.get("asinRedirect"):
        return dict(id=task["id"], asin=task["asin"], lease=task["lease"],
                    result="empty", price=None, note=data["error"], asinRedirect=True,
                    selectedAsin=data.get("selectedAsin"), mediaAsin=data.get("mediaAsin"),
                    observed=data["observed"], url=data["url"]), False
    if data.get("pageMissing"):
        return dict(id=task["id"], asin=task["asin"], lease=task["lease"],
                    result="empty", price=None, note=data["error"], pageMissing=True,
                    observed=data["observed"], url=data["url"]), False
    if data.get("error"):
        return dict(
            id=task["id"],
            asin=task["asin"],
            lease=task["lease"],
            result="error",
            price=None,
            note=data["error"],
        ), bool(data.get("stop"))
    if data.get("missing"):
        row = evidence(
            task,
            url,
            data["observed"],
            False,
            None,
            price=data.get("price"),
            note=(data["missing"] if data["missing"].startswith(("明确缺货", "库存不足 · 仅剩", "延迟发货"))
                  else "缺项清零 · " + data["missing"]),
        )
        if data.get("thirdParty"):
            row.update(referencePrice=row["price"], price=None)
            row.update(shipper=data["shipper"], observed=data["observed"], url=data["url"],
                       thirdParty=True, note=data["missing"])
        if data.get("title") and data.get("image"):
            row.update(title=data["title"], image=data["image"])
        return row, False
    row = evidence(
        task,
        url,
        data["observed"],
        data["stock"],
        data["delivery"],
        data["price"],
        "配送窗口 %s 天 · %s · %s"
        % (task["deliveryDays"], data["stockText"], data["arrival"]),
    )
    row["shipper"] = data["shipper"]
    if row["result"] == "empty" and data["delivery"] is False:
        row["note"] = row["note"][:460] + " · 同时配送超时"
    if row["result"] == "error" and row["note"] == "采购价无效":
        row.update(result="empty", price=None, note="缺项清零 · 价格无效")
    if data.get("title") and data.get("image"):
        row.update(title=data["title"], image=data["image"])
    return row, False
