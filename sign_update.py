"""Run locally after build_exe.py, then publish both dist files on the same stable tag."""
from pathlib import Path
import json
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from desk import VERSION
from live import protect
import updater

if __name__ == "__main__":
    exe = Path("dist/AtlasRelay.exe")
    key = Ed25519PrivateKey.from_private_bytes(protect(Path(".private/release.dpapi").read_bytes(), True))
    size, sha = exe.stat().st_size, updater.digest(exe)
    sig = key.sign(updater.payload(VERSION, size, sha))
    raw = json.dumps(dict(version=VERSION, size=size, sha256=sha, signature=sig.hex())).encode()
    updater.verify(raw)
    exe.with_suffix(".json").write_bytes(raw)
