"""Signed releases for the Windows one-file build."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

BASE = "https://github.com/kironlie168/StockWatch/releases"
PUBLIC = bytes.fromhex("65eefc7e908cbe62944cbe84ecc49743800b842e456b2836881a2ff9985cdf5c")
MAX_SIZE = 220 * 1024 * 1024


def version(s):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", s):
        raise ValueError("版本号无效")
    return tuple(map(int, s.split(".")))


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def payload(v, size, sha):
    return f"AtlasRelay.exe\n{v}\n{size}\n{sha}\n".encode("ascii")


def verify(raw):
    if len(raw) > 4096:
        raise ValueError("更新清单过大")
    m = json.loads(raw)
    v, n, h = m["version"], m["size"], m["sha256"]
    version(v)
    if type(n) is not int or not 0 < n <= MAX_SIZE or not re.fullmatch("[0-9a-f]{64}", h):
        raise ValueError("更新清单无效")
    Ed25519PublicKey.from_public_bytes(PUBLIC).verify(
        bytes.fromhex(m["signature"]), payload(v, n, h))
    return m


def valid(path, m):
    return path.is_file() and path.stat().st_size == m["size"] and digest(path) == m["sha256"]


def prepare(folder, current):
    with urlopen(BASE + "/latest/download/AtlasRelay.json", timeout=15) as response:
        raw = response.read(4097)
    m = verify(raw)
    v = m["version"]
    if version(v) <= version(current):
        return None
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "pending.exe"
    if not valid(exe, m):
        part = folder / "download.part"
        try:
            with urlopen(f"{BASE}/download/v{v}/AtlasRelay.exe", timeout=45) as response, part.open("wb") as f:
                left = m["size"]
                while chunk := response.read(256 * 1024):
                    left -= len(chunk)
                    if left < 0:
                        raise ValueError("文件超长")
                    f.write(chunk)
            if not valid(part, m):
                raise ValueError("安装包校验失败")
            part.replace(exe)
        finally:
            part.unlink(missing_ok=True)
    (folder / "pending.json").write_bytes(raw)
    return v


def child(args, wait=False, resume=None):
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    env.pop("ATLAS_RESUME", None)
    if resume:
        env["ATLAS_RESUME"] = json.dumps(resume)
    options = dict(env=env, close_fds=True)
    if wait:
        subprocess.run(args, check=True, timeout=90, **options)
    else:
        subprocess.Popen(args, **options)


def handoff(folder, tray, resume=None):
    # A separate bootloader is needed because Windows locks a running EXE.
    helper = folder / "install.exe"
    shutil.copyfile(sys.executable, helper)
    child([str(helper), "--install-update", sys.executable, str(os.getpid()), "tray" if tray else "show"], resume=resume)


def replace(source, target, expected):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, suffix=".tmp") as f:
        tmp = Path(f.name)
    try:
        shutil.copyfile(source, tmp)
        if digest(tmp) != expected:
            raise ValueError("文件校验失败")
        for i in range(60):
            try:
                tmp.replace(target)
                return
            except PermissionError:
                if i == 59:
                    raise
                time.sleep(0.5)
    finally:
        tmp.unlink(missing_ok=True)


def install(folder, target, current, tray):
    helper = folder / "install.exe"
    previous = folder / "previous.exe"
    old = digest(helper)
    if (not target.is_absolute() or target.suffix.lower() != ".exe" or target.is_symlink()
            or target.parent == folder or digest(target) != old):
        raise ValueError("原程序已变更，取消更新")
    args = [str(target)] + (["--tray"] if tray else [])
    swapped = False
    try:
        m = verify((folder / "pending.json").read_bytes())
        if version(m["version"]) <= version(current):
            raise ValueError("版本已变更")
        shutil.copyfile(target, previous)
        if digest(previous) != old:
            raise ValueError("备份校验失败")
        replace(folder / "pending.exe", target, m["sha256"])
        swapped = True
        child([str(target), "--self-check"], wait=True)
        resume = json.loads(os.environ.get("ATLAS_RESUME", "null"))
        if resume and resume.get("version") == m["version"]:
            child(args, resume=resume)
        else:
            child(args)
    except Exception:
        if swapped:
            replace(previous, target, old)
        (folder / "failed").write_text(current, encoding="ascii")
        child(args)
        raise


def installer(folder, current, args):
    import psutil
    if Path(sys.executable) != folder / "install.exe" or len(args) != 3:
        return 1
    try:
        try:
            psutil.Process(int(args[1])).wait(timeout=45)
        except psutil.NoSuchProcess:
            pass
        install(folder, Path(args[0]), current, args[2] == "tray")
        return 0
    except Exception as exc:
        (folder / "error.log").write_text(f"{type(exc).__name__} {exc}", encoding="utf8")
        return 1
