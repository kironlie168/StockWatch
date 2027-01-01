"""Choose a socket before sending HTTP. One TLS identity and device key on both paths."""
import hashlib
import http.client
import json
import re
import os
import tempfile
import socket
import ssl
import time
import urllib.request
from ipaddress import IPv4Address, IPv4Network

import psutil
import store

def validate(data):
    if not isinstance(data, dict) or set(data) != {"lan","tail","dns","pin"} or not all(
            isinstance(v,str) for v in data.values()):
        raise ValueError("连接配置格式错误")
    if not any(IPv4Address(data["lan"]) in IPv4Network(n)
               for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
        raise ValueError("局域网地址无效")
    if IPv4Address(data["tail"]) not in TAIL or not re.fullmatch(
            r"[a-zA-Z0-9-]{1,63}\.[a-zA-Z0-9-]{1,63}\.ts\.net", data["dns"]):
        raise ValueError("Tailscale 地址无效")
    if not re.fullmatch("[0-9A-F]{64}",data["pin"]):
        raise ValueError("服务器指纹格式错误")
    return data


def read_profile(path):
    if path.stat().st_size > 2048:
        raise ValueError("连接配置过大")
    return validate(json.loads(path.read_text("utf-8-sig")))


def load():
    try:
        data = read_profile(store.DATA / "atlas-site.json")
        confirm(data)
        return data
    except (OSError, ValueError, ssl.SSLError):
        return {}


def confirm(data):
    cert = (store.ROOT / "i7.crt").read_text("ascii")
    if not pinned(store.server_host(), ssl.PEM_cert_to_DER_cert(cert), data):
        raise ValueError("连接配置与已保存的服务器不一致")


def save(data):
    global PROFILE
    validate(data)
    confirm(data)
    store.DATA.mkdir(parents=True,exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=store.DATA)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            json.dump(data, f)
        os.replace(tmp, store.DATA / "atlas-site.json")
        PROFILE = data
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


TAIL = IPv4Network("100.64.0.0/10")
_retry = {}
_last = {}


def pinned(host, der, profile=None):
    site = PROFILE if profile is None else profile
    return host == site.get("lan") and hashlib.sha256(der).hexdigest().upper() == site.get("pin")


PROFILE = load()


def tail_address(site):
    # Only use the private overlay. Never connect to a public DNS answer.
    if not any(n.family == socket.AF_INET and IPv4Address(n.address) in TAIL
               for n in psutil.net_if_addrs().get("Tailscale", ())):
        return None
    try:
        address = socket.gethostbyname(site["dns"] + ".")
        if IPv4Address(address) in TAIL:
            return address
    except OSError:
        pass
    address = site["tail"]
    return address if IPv4Address(address) in TAIL else None


def channel(port=8795):
    return _last.get(port, "局域网")


def connect(host, port, context, timeout, bootstrap=False, profile=None):
    site = PROFILE if profile is None else profile
    if host != site.get("lan"):
        with socket.create_connection((host, port), timeout) as raw:
            return context.wrap_socket(raw, server_hostname=host)
    # A successful alternate route defers LAN probes independently for each API.
    prefer_tail = _retry.get(port, 0) > time.monotonic()
    failure = None
    for remote in (prefer_tail, not prefer_tail):
        address = tail_address(site) if remote else host
        if not address:
            continue
        try:
            with socket.create_connection((address, 8795 if remote else port),
                                          min(timeout, 3 if remote else 1.5)) as raw:
                conn = context.wrap_socket(raw, server_hostname=host)
        except ssl.SSLError:
            raise
        except OSError as exc:
            failure = exc
            continue
        if not pinned(host, conn.getpeercert(binary_form=True), site):
            conn.close()
            raise ssl.SSLCertVerificationError("设备中心指纹不符，已停止连接")
        conn.settimeout(timeout)
        if not bootstrap:
            _last[port] = "Tailscale" if remote else "局域网"
            if not remote:
                _retry.pop(port, None)
            elif not prefer_tail:
                _retry[port] = time.monotonic() + 60
        return conn
    raise failure or OSError("无法连接设备中心")


class Connection(http.client.HTTPSConnection):
    def connect(self):
        self.sock = connect(self.host, self.port, self._context, self.timeout)


class Handler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(Connection, req, context=self._context)
