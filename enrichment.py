"""CD Amazon.fr enrichment protocol. One lease per claimed item."""
import re
import store
from amazon_fr import parse_detail

PURPOSE = "amazon-fr-v1"
FIELDS = ("title", "image", "url", "observed", "price", "stock", "delivery",
          "stockText", "arrival", "shipper", "thirdParty", "pageMissing",
          "asinRedirect", "mediaAsin", "selectedAsin")


def validate(t, shop):
    if not (isinstance(t, dict) and t.get("shop") == shop
            and isinstance(t.get("asin"), str) and store.ASIN.fullmatch(t["asin"])
            and all(isinstance(t.get(k), str) and re.fullmatch("[0-9a-f]{32}", t[k])
                    for k in ("id", "lease"))
            and type(t.get("deliveryDays")) is int and 1 <= t["deliveryDays"] <= 60):
        raise ValueError("补属性任务格式异常或店铺不符")


class Queue:
    def __init__(self, client):
        self.client, self.shop = client, client.shop

    def call(self, op, data):
        reply = self.client.call(op, dict(data, purpose=PURPOSE, shop=self.shop))
        if reply.get("purpose") != PURPOSE or reply.get("shop") != self.shop:
            raise ValueError("补属性队列或店铺不符")
        return reply

    def probe(self):
        reply = self.call("claim", {"probe": True})
        if reply.get("task") is not None:
            raise ValueError("补属性连接检查异常")
        return reply


def parse(asin, url, html, title, days):
    row = parse_detail(asin, url, html, title, days=days)
    reason = row.pop("error", "")
    if row.pop("stop", False):
        return {"stop": reason}
    if reason:
        # Only explicit offer evidence can disqualify a candidate.
        if (row.get("read_failed") or row.get("observed") != asin or not row.get("url")
                or row.get("pageMissing") or row.get("asinRedirect")):
            return {"retry": reason}
        return dict(row, asin=asin, result="empty", itemError=True, label="商品不合格", note=reason)
    return dict(row, asin=asin, result="ok", label="已读取属性", note="")


def payload(t, r):
    if t["asin"] != r.get("asin"):
        raise ValueError("补属性商品不符")
    data = {k:t[k] for k in ("asin", "lease", "id", "deliveryDays")}
    if r["result"] == "error":
        return dict(data, error=r.get("note") or "页面读取失败")
    if r.get("itemError") and r.get("note"):
        data.update(itemError=True, error=r["note"])
    elif not (r["result"] == "ok" and r.get("title") and r.get("image")
              and r.get("observed") == t["asin"] and r.get("shipper") == "Amazon"
              and type(r.get("stock")) is bool):
        raise ValueError("缺少补属性依据")
    data.update({k:r[k] for k in FIELDS if k in r})
    return data


def receipt(reply, r):
    reason = reply.get("reason")
    if type(reply.get("dropped")) is not bool or not isinstance(reason, str):
        raise ValueError("补属性回执不完整")
    if reply["dropped"]:
        label = "已登记下架" if "下架" in reason else "新品已淘汰"
    elif reason:
        label = "已登记清零" if "清零" in reason else "未补入"
        r["result"] = "error"
    elif r["result"] != "ok":
        raise ValueError("补属性回执不符")
    else:
        label = "已补属性"
    r.update(label=label, note=reason)
    return ("重复回执 · " if reply.get("duplicate") else "") + label
