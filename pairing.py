"""Discover only local AtlasRelay announcements. A beacon never establishes trust."""
import hashlib
import re
import socket
import ssl
import time
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

import psutil
import store
import routes

BEACON = b"AtlasRelay/Center/1"
LAN = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def networks():
    for nics in psutil.net_if_addrs().values():
        for nic in nics:
            if nic.family == socket.AF_INET and nic.netmask:
                addr = IPv4Address(nic.address)
                if any(addr in net for net in LAN):
                    yield IPv4Network((nic.address, nic.netmask), strict=False)


def listen(timeout=5.0):
    nets = tuple(networks())
    found = set()
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("", 18795))
        while time.monotonic() < deadline:
            sock.settimeout(max(.01, deadline - time.monotonic()))
            try:
                data, (host, _) = sock.recvfrom(64)
            except TimeoutError:
                break
            ip = IPv4Address(host)
            if data == BEACON and any(ip in net for net in LAN) and any(ip in net for net in nets):
                found.add(host)
                if len(found) >= 4:
                    break
    return sorted(found)


def fingerprint(pem):
    der = ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
    return hashlib.sha256(der).hexdigest().upper()


def formatted(pem):
    value = fingerprint(pem)
    return "\n".join("  ".join(value[i:i+8] for i in range(start, start+32, 8))
                     for start in (0, 32))


def peer(host, context, profile=None):
    with routes.connect(host, 8795, context, 3, bootstrap=True, profile=profile) as conn:
        return conn.getpeercert(binary_form=True)


def fetch(host, profile=None):
    ip = IPv4Address(host)
    if not any(ip in net for net in LAN):
        raise ValueError("自动获取只支持局域网 IPv4 地址")
    # First handshake fetches the public leaf only. Never send HTTP or credentials.
    first = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    first.check_hostname = False
    first.verify_mode = ssl.CERT_NONE
    der = peer(host, first, profile)
    pem = ssl.DER_cert_to_PEM_cert(der).encode("ascii")
    trusted = store.cert_context(pem)
    if peer(host, trusted, profile) != der:
        raise ValueError("连接期间证书发生变化，请联系管理员")
    return pem


def legacy_dirs():
    from PySide6.QtCore import QStandardPaths
    desktop = Path(QStandardPaths.writableLocation(QStandardPaths.DesktopLocation))
    directory = desktop / "亚马逊盘点"
    if directory.resolve() != store.ROOT.resolve():
        yield directory


def legacy():
    for folder in legacy_dirs():
        try:
            host = str(IPv4Address((folder / "server.txt").read_text("utf-8-sig").strip()))
            pem = (folder / "i7.crt").read_bytes()
            fingerprint(pem)
            yield host, pem, folder
        except (OSError, ValueError):
            continue


def candidates(address=""):
    if address is None:
        hosts = listen()
        if not hosts and routes.PROFILE:
            return [routes.PROFILE["lan"]]
        if not hosts:
            raise ValueError("未收到局域网广播。确认在同一网络，或输入 IP 后点击获取证书。")
        return hosts
    if address.strip():
        return [str(IPv4Address(address.strip()))]
    try:
        return [store.server_host()]
    except ValueError:
        pass
    if routes.PROFILE:
        return [routes.PROFILE["lan"]]
    old = list(legacy())
    if old:
        return [old[0][0]]
    return candidates(None)


def match(host, pem):
    pin = fingerprint(pem)
    if (store.ROOT / "i7.crt").exists():
        try:
            saved = store.server_host()
        except ValueError:
            saved = None
        if saved in (None, host):
            if fingerprint((store.ROOT / "i7.crt").read_bytes()) != pin:
                raise ValueError("服务器证书已变化，已停止连接。请向管理员核对后手动导入。")
            return True
    for old, crt, _ in legacy():
        if old == host:
            if fingerprint(crt) != pin:
                raise ValueError("证书与旧版不符，已停止连接。请联系管理员核实。")
            return True
    return host == routes.PROFILE.get("lan") and pin == routes.PROFILE.get("pin")


def reuse(host, pem):
    """Copy only the encrypted blob for the identical, already trusted endpoint."""
    import live
    target = store.DATA / (host + ".dpapi")
    if target.exists():
        return False
    for old, cert, root in legacy():
        if old != host or fingerprint(cert) != fingerprint(pem):
            continue
        path = root / "data" / target.name
        if not path.is_file():
            continue
        protected = path.read_bytes()
        if not re.fullmatch(b"[0-9a-f]{64}", live.protect(protected, True)):
            raise ValueError("旧配对无效，需重新配对")
        store.DATA.mkdir(exist_ok=True)
        with target.open("xb") as f:
            f.write(protected)
        return True
    return False
