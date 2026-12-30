"""Local-only runs. The CD adapter exposes two read-only snapshot requests."""

import csv, io, json, random, re, sqlite3, ssl, urllib.request as http
from pathlib import Path
from datetime import datetime
from decimal import Decimal
from ipaddress import IPv4Address

import os, sys

# One-file builds unpack into a temporary directory. Keep state outside it.
ROOT = (Path(os.environ["LOCALAPPDATA"]) / "StockWatch"
        if getattr(sys, "frozen", False) else Path(__file__).resolve().parent)
DATA = ROOT / "data"
OUT = ROOT / "reports"
ASIN = re.compile("[A-Z0-9]{10}")


def now():
    return datetime.now().isoformat(" ", timespec="seconds")


def dump(x):
    return json.dumps(x, ensure_ascii=False)


def codes(text):
    items = list(
        dict.fromkeys(s.upper() for s in re.split(r"[,，、;；\s]+", text.strip()) if s)
    )
    bad = [a for a in items if not ASIN.fullmatch(a)]
    if bad:
        raise ValueError("ASIN 须为 10 位字母或数字，请检查 " + "、".join(bad[:4]))
    if not 1 <= len(items) <= 10000:
        raise ValueError("请输入 1 至 10,000 个 ASIN")
    return items


def read_ids(path):
    path = Path(path)

    def parse(rows):
        rows = iter(rows)
        header = next(rows, ())
        names = [str(c).strip().upper() for c in header]
        idx = names.index("ASIN") if "ASIN" in names else 0
        values = [] if "ASIN" in names else [str(header[0] or "")] if header else []
        for r in rows:
            if len(r) > idx and r[idx] is not None:
                values.append(str(r[idx]))
        return codes("\n".join(values))

    if path.suffix.lower() == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            return parse(wb.active.values)
        finally:
            wb.close()
    try:
        text = path.read_text("utf-8-sig")
    except UnicodeDecodeError:
        text = path.read_text("gb18030")
    if path.suffix.lower() == ".txt":
        return codes(text)
    return parse(
        csv.reader(
            io.StringIO(text), delimiter=";" if ";" in text.split("\n")[0] else ","
        )
    )


class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def server_host():
    try:
        return str(IPv4Address((ROOT / "server.txt").read_text("utf-8-sig").strip()))
    except (OSError, ValueError) as exc:
        raise ValueError("请在程序目录的 server.txt 中填写 CD 服务器的 IPv4 地址") from exc


def cert_context(pem):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=pem.decode('ascii'))
    return ctx


def server_context():
    cert = ROOT / "i7.crt"
    if not cert.is_file():
        raise ValueError("请在程序目录放置 CD 服务器的可信证书 i7.crt")
    return cert_context(cert.read_bytes())


def snapshot(shop, count):
    if shop not in ("CD1", "CD2") or not 1 <= count <= 10000:
        raise ValueError("店铺或数量无效")
    host = server_host()
    op = http.build_opener(
        http.ProxyHandler({}),
        NoRedirect(),
        http.HTTPSHandler(context=server_context()),
    )

    def read(route):
        with op.open(
            f"https://{host}:8794/api/" + route + shop, timeout=25
        ) as response:
            return response.read().decode("utf-8-sig")

    m = json.loads(read("biz/summary?shop="))
    days = m["operating"]["settings"]["deliveryDays"]
    if type(days) != int or not 1 <= days <= 60:
        raise ValueError("请核对店铺配送窗口")
    if m["pushAlert"].get("message") or m["pulse"].get("expired"):
        raise ValueError("正式服务有推送告警或过期任务，暂缓取样")
    # pressure.items contains only exceptions and queued items. The eligible export is the pool.
    body = read("offers?group=eligible&sort=sku&dir=asc&export=csv&shop=")
    choices = {}
    for r in csv.DictReader(io.StringIO(body)):
        a = r["ASIN"]
        if (
            ASIN.fullmatch(a)
            and r["新盘点"] in ("ok", "late", "empty")
            and r["采集时间"]
        ):
            choices[a] = dict(
                result=r["新盘点"], price=r["新采购价 EUR"], observed=r["采集时间"]
            )
    if not choices:
        raise ValueError("当前店铺没有带历史盘点结果的可比商品")
    return {
        a: choices[a] for a in random.sample(list(choices), min(count, len(choices)))
    }, days


def price(row):
    v = row.get("price") or row.get("referencePrice")
    return "" if v in (None, "") else format(Decimal(str(v)), ".2f")


def diff(b, r):
    if r.get("result") not in ("ok", "empty", "late"):
        return "采集异常"
    if not b:
        return "—"
    labels = []
    if (b["result"] == "ok") != (r["result"] == "ok"):
        labels.append("补货判断")
    elif b["result"] != r["result"]:
        labels.append("结果不同")
    if price(b) != price(r):
        labels.append("价格变化" if price(b) and price(r) else "单边有价")
    return " / ".join(labels) or "一致"


def flat(a, b, r):
    return [
        r.get("asin", a),
        r.get("label", "异常"),
        price(r),
        r.get("shipper", ""),
        {"ok": "合格", "late": "超时", "empty": "不可补"}.get(b.get("result"), "—"),
        price(b),
        r.get("ack") or diff(b, r),
        r.get("sec", ""),
        r.get("time", ""),
        b.get("observed", ""),
        r.get("note", ""),
        r.get("title", ""),
        r.get("image", ""),
    ]


HEAD = [
    "ASIN",
    "本次判断",
    "价格 €",
    "发货方",
    "原判断",
    "原价 €",
    "对照",
    "用时 (秒)",
    "完成时间",
    "原盘点时间",
    "说明",
    "标题",
    "主图",
]


class History:
    def __init__(self, path=None):
        DATA.mkdir(exist_ok=True)
        self.conn = sqlite3.connect(path or DATA / "history.sqlite", timeout=5)
        self.conn.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=FULL;
        CREATE TABLE IF NOT EXISTS job(id INTEGER PRIMARY KEY,created TEXT,name TEXT,cfg TEXT);
        CREATE TABLE IF NOT EXISTS item(job INTEGER,asin TEXT,base TEXT,outcome TEXT,PRIMARY KEY(job,asin));
        CREATE TABLE IF NOT EXISTS log(job INTEGER,at TEXT,msg TEXT);
        CREATE INDEX IF NOT EXISTS log_by_job ON log(job);
        """)

    def create(self, name, cfg, items):
        if not items or any(not ASIN.fullmatch(a) for a in items):
            raise ValueError("商品清单无效")
        with self.conn as c:
            j = c.execute(
                "INSERT INTO job(created,name,cfg) VALUES(?,?,?)",
                (now(), name, dump(cfg)),
            ).lastrowid
            c.executemany(
                "INSERT INTO item VALUES(?,?,?,NULL)",
                ((j, a, dump(b)) for a, b in items.items()),
            )
        return j

    def jobs(self):
        return self.conn.execute(
            "SELECT id,created,name FROM job ORDER BY id DESC"
        ).fetchall()

    def config(self, j):
        row = self.conn.execute("SELECT cfg FROM job WHERE id=?", (j,)).fetchone()
        if row is None:
            raise ValueError("未找到盘点批次，请重新选择批次")
        return json.loads(row[0])

    def rows(self, j):
        return [
            (a, json.loads(b), json.loads(r) if r else None)
            for a, b, r in self.conn.execute(
                "SELECT asin,base,outcome FROM item WHERE job=? ORDER BY rowid", (j,)
            )
        ]

    def log(self, j, msg):
        with self.conn as c:
            c.execute("INSERT INTO log VALUES(?,?,?)", (j, now(), msg))

    def record(self, j, a, r):
        with self.conn as c:
            if (
                c.execute(
                    "UPDATE item SET outcome=? WHERE job=? AND asin=? AND outcome IS NULL",
                    (dump(r), j, a),
                ).rowcount
                != 1
            ):
                raise ValueError("重复或未知任务")

    def export(self, j, path):
        cfg = self.config(j)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(HEAD + ["邮编", "配送天数", "批次"])
            for a, b, r in self.rows(j):
                line = flat(a, b, r or {"label": "未完成"})
                if not r:
                    line[6] = "—"
                w.writerow(
                    [
                        "'" + s
                        if isinstance(s, str)
                        and s.lstrip().startswith(("=", "+", "-", "@"))
                        else s
                        for s in line
                    ]
                    + ["93120", (r or {}).get("days", cfg["days"]), j]
                )
