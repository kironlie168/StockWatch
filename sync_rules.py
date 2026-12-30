"""Build the standalone parser from CD's Yingdao source, without any queue client."""
import argparse
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT = Path.home() / "Documents/deepseek-harness/default-workspace/cd-next/yingdao"


def extract(path, start, end=None):
    text = path.read_text(encoding="utf-8-sig")
    first = text.index(start)
    return text[first:text.index(end, first) if end else None].rstrip() + "\n"


def rules(src):
    return {
        "amazon_fr.py": "import re,json,urllib.parse,france\nfrom html.parser import HTMLParser\n"
        + extract(src / "amazon_fr.py", "plain = france.plain", "\nDEFAULT_SERVER ="),
        "check.py": "import re,urllib.parse,amazon_fr\nfrom decimal import Decimal\n"
        + extract(src / "cd_check.py", "def evidence("),
        "france.py": (src / "france.py").read_text(encoding="utf-8-sig"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    changes = {}
    for name, code in rules(args.source).items():
        compile(code, name, "exec")
        path = HERE / name
        if path.read_text(encoding="utf8").rstrip() != code.rstrip():
            changes[path] = code
    if not changes:
        print("CD rules match")
    elif not args.apply:
        raise SystemExit("Different: " + ", ".join(p.name for p in changes))
    else:
        for path, code in changes.items():
            tmp = path.with_suffix(".py.tmp")
            tmp.write_text(code, encoding="utf8")
            tmp.replace(path)
            print("Updated", path.name)
