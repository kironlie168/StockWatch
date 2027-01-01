"""One EXE, two processes. No listening TCP port or remote shell."""
import json
import mmap
import os
import queue
import secrets
import struct
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path

import live
import store

SIZE = 8192
UP, DOWN = 16, SIZE + 16
CHANNEL = "STOCKWATCH_PRIVATE_CHANNEL"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
DELAYS = (10, 30, 60)


def startup(enabled=None):
    import winreg
    value = f'"{sys.executable}" --tray'
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0,
                            winreg.KEY_QUERY_VALUE | (winreg.KEY_SET_VALUE if enabled is not None else 0)) as key:
        try:
            existing = winreg.QueryValueEx(key, "AtlasRelay")[0]
        except FileNotFoundError:
            existing = ""
        if enabled is None:
            return existing == value
        if existing and existing != value:
            raise ValueError("已有其他路径的 AtlasRelay 自启项，请先检查")
        if enabled:
            if len(value) > 255:
                raise ValueError("程序路径过长")
            winreg.SetValueEx(key, "AtlasRelay", 0, winreg.REG_SZ, value)
        elif existing:
            winreg.DeleteValue(key, "AtlasRelay")
        return enabled


def log(message):
    try:
        path = store.DATA / "guardian.log"
        if path.exists() and path.stat().st_size > 512000:
            path.replace(path.with_suffix(".old"))
        with path.open("a",encoding="utf8") as f:
            print(store.now(),message,file=f)
    except OSError:
        pass


def memory(name):
    return mmap.mmap(-1, DOWN + SIZE, tagname="Local\\" + name)


def write(buf, offset, data):
    # Single writer per direction. Discard torn frames instead of blocking Qt.
    raw = json.dumps(data, ensure_ascii=False, separators=(",",":")).encode()
    if len(raw) > SIZE - 8:
        raise ValueError("守护消息过长")
    buf[offset:offset+8] = bytes(8)
    buf[offset+8:offset+8+len(raw)] = raw
    buf[offset:offset+8] = struct.pack("<II",len(raw),zlib.crc32(raw))


def read(buf, offset):
    size, crc = struct.unpack("<II",buf[offset:offset+8])
    if not 0 < size <= SIZE-8:
        return None
    raw = buf[offset+8:offset+8+size]
    if zlib.crc32(raw) != crc:
        return None
    return json.loads(raw)


def recovery(last, safe, now):
    if not last:
        return None
    p = last["payload"]
    if (safe and 0 <= now-last["at"] < 3 and last["host"] and p["job"]
            and p["state"] in ("standby","running") and not p["inflight"]
            and p["config"]["limit"] == 0):
        return dict(host=last["host"], config=p["config"])
    if p["state"] in ("protected","cooldown","stopping","running") or p["inflight"]:
        return {"protected": True}
    return None


def heartbeat(host, payload, out, generation):
    try:
        client = live.Client("CD1")
        if client.center == f"https://{host}:8795":
            result = client.call("heartbeat", payload)
            out.put((generation, result))
            return
    except Exception:
        pass
    out.put((generation, None))


def run(args):
    """Only an abnormal process exit triggers a restart. Never kill a slow client."""
    failures = []
    inbox = queue.Queue()
    last = resume = child = buf = None
    start_at = next_send = 0
    network = "连接中"
    misses = 0
    generation = 0
    marker = store.DATA / "device-center"
    log(f"守护启动 PID={os.getpid()}")
    while True:
        now = time.monotonic()
        if child is not None and child.poll() is not None:
            code = child.returncode
            last = read(buf, UP) or last
            intentional = buf[2] or code == 0
            resume = recovery(last, buf[0] and not buf[1], now)
            buf.close()
            child = buf = None
            if intentional:
                log("工作台正常退出，守护结束")
                return 0
            failures = [t for t in failures if now-t < 600] + [now]
            delay = DELAYS[len(failures)-1] if len(failures)<=len(DELAYS) else float("inf")
            start_at = now + delay
            generation += 1
            next_send = 0
            log(f"工作台异常退出 code={code} 第{len(failures)}次 延迟={delay} 恢复={bool(resume and 'config' in resume)}")
        if child is None and start_at == float("inf") and (store.DATA / "show").exists():
            start_at = now
            resume = {"protected": True}
        if child is None and now >= start_at:
            name = "AtlasRelay-" + secrets.token_hex(24)
            buf = memory(name)
            generation += 1
            next_send = 0
            pending = None
            sent_ack = None
            write(buf,DOWN,dict(at=now,network=network,resume=resume))
            env = dict(os.environ, **{CHANNEL:name})
            os.environ.pop("ATLAS_RESUME", None)
            child = subprocess.Popen([sys.executable,"--workbench",*args],env=env,close_fds=True)
            log(f"工作台启动 PID={child.pid}")
            args = ["--tray"]
        current = read(buf,UP) if buf is not None else None
        if current:
            last = current
        if not inbox.empty():
            gen,result = inbox.get()
            if gen == generation:
                misses = 0 if result else min(4,misses+1)
                network = live.routes.channel() if result else "重连中"
                next_send = now + min(45,3*2**misses)
                cmd = result.get("command") if result else None
                if cmd and current and cmd.get("session")==current["payload"]["session"]:
                    pending = dict(cmd=cmd,until=sent+min(6,cmd.get("ttl",0)/1000))
        if current:
            ack = current["payload"]["ack"]
            if ack and ack["id"] != sent_ack and next_send != float("inf"):
                next_send = 0
            if pending and (now>=pending["until"] or (ack and ack["id"]==pending["cmd"]["id"])):
                pending = None
            write(buf,DOWN,dict(at=now,network=network,request=pending))
        if last and last["host"] and now>=next_send:
            try:
                enabled = marker.read_text("ascii").strip()==last["host"]==store.server_host()
            except (ValueError,OSError):
                enabled = False
            if enabled:
                payload = last["payload"].copy()
                if not current or now-current["at"] > 4:
                    detail = ("频繁崩溃，请重新打开工作台" if start_at==float("inf") else
                              f"工作台异常，{max(0,int(start_at-now))} 秒后重启" if child is None else
                              "正在等待工作台响应")
                    payload.update(state="busy",detail=detail,rate=0)
                payload["detail"] = "守护在线 · "+payload["detail"]
                sent = now
                sent_ack = (payload.get("ack") or {}).get("id")
                next_send = float("inf")
                threading.Thread(target=heartbeat,args=(last["host"],payload,inbox,generation),daemon=True).start()
        time.sleep(.15)
