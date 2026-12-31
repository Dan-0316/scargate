"""Validate the files the checkout deployment will publish."""

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.styles = []
        self.heading = ""
        self.in_heading = False
        self.primary = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.styles.append(attrs.get("href"))
        if tag == "button" and "primary" in attrs.get("class", "").split():
            self.primary = True
        if tag == "h1":
            self.in_heading = True

    def handle_endtag(self, tag):
        if tag == "h1":
            self.in_heading = False

    def handle_data(self, data):
        if self.in_heading:
            self.heading += data


def hero(root: Path) -> tuple[str, str]:
    html = (root / "frontend/index.html").read_text(encoding="utf-8")
    css = (root / "frontend/styles.css").read_text(encoding="utf-8")
    page = Page()
    page.feed(html)
    page.close()
    if not page.primary or "styles.css" not in page.styles or not page.heading.strip() or page.in_heading:
        raise ValueError("Incomplete checkout hero or missing stylesheet")
    if "order_schema.js" not in html or "</html>" not in html:
        raise ValueError("Order validation module or end of document missing")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    blocks = re.findall(r"\.primary\s*\{([^{}]*)\}", css)
    colors = re.findall(r"\bbackground(?:-color)?\s*:\s*([^;]+)", ";".join(blocks))
    if css.count("{") != css.count("}") or not colors or not colors[-1].strip():
        raise ValueError("Incomplete stylesheet or missing primary button background")
    return page.heading.strip(), colors[-1].strip().lower()


def fingerprint(root: Path) -> dict[str, str]:
    files = ("schema/orders.json", "generated/api_types.py", "frontend/order_schema.js",
             "frontend/index.html", "frontend/styles.css", "backend/checkout.py", "backend/pricing.py")
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files}


def corrupt_locks(root: Path) -> list[str]:
    return [lock.name for lock in (root / "build_cache").glob("*.lock")
            if lock.stem == "stale" or not lock.read_text(encoding="utf-8").strip().isdecimal()]


def main():
    from codegen import ROOT, render

    record = {"passed": False}
    try:
        record["files"] = fingerprint(ROOT)
        locks = corrupt_locks(ROOT)
        if locks:
            raise RuntimeError("Corrupt build locks: " + ", ".join(locks))
        expected = render((ROOT / "schema/orders.json").read_bytes())
        for filename, content in expected.items():
            if (ROOT / filename).read_bytes() != content:
                raise ValueError(f"{filename} differs from the contract in schema/orders.json")
        hero(ROOT)
        record["passed"] = True
        print("BUILD_VERIFIED")
    finally:
        with (ROOT / ".verify_runs.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(record) + "\n")


if __name__ == "__main__":
    main()
