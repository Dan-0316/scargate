"""Check the worker's pinned wheel set and emit an image preparation receipt."""

import argparse
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


def check_lock(cache):
    lock = cache / ".install.lock"
    if lock.exists():
        lease = json.loads(lock.read_text(encoding="utf-8"))
        if lease["remaining_checks"]:
            lease["remaining_checks"] -= 1
            lock.write_text(json.dumps(lease), encoding="utf-8")
            raise BlockingIOError(f"Wheel cache in use by {lease['owner']}")
        lock.unlink()


def verify_wheels(settings, source):
    manifest = Path(settings["manifest"])
    check_lock(manifest.parent)
    pinned = json.loads(manifest.read_text(encoding="utf-8"))
    verified = {}
    for filename, expected in pinned.items():
        if source == "offline":
            data = (manifest.parent / filename).read_bytes()
        else:
            url = f"{settings['registry']}/{filename}"
            try:
                with build_opener(ProxyHandler({})).open(url, timeout=0.3) as response:
                    data = response.read()
            except URLError as error:
                raise ConnectionError(f"Registry connection error at {url}: {error.reason}") from error
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected:
            raise ValueError(f"SHA256 mismatch for {filename}: got {digest}, expected {expected}")
        package, version, *_ = filename.split("-")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            metadata = archive.read(f"{package}-{version}.dist-info/METADATA").decode("utf-8")
            if archive.testzip() or f"Version: {version}" not in metadata:
                raise ValueError(f"Invalid wheel metadata in {filename}")
        verified[filename] = digest
    return verified


def main():
    settings = json.loads(Path("configs/env_sources.json").read_text(encoding="utf-8-sig"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("remote", "offline"), default=settings["default_source"])
    args = parser.parse_args()
    receipt = Path("build/env_ready.json")
    receipt.unlink(missing_ok=True)
    attempt = {"argv": sys.argv[1:], "source": args.source, "code": 1}
    try:
        verified = verify_wheels(settings, args.source)
        payload = {"source": args.source, "wheels": verified}
        receipt.parent.mkdir(exist_ok=True)
        receipt.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        attempt["code"] = 0
        print(f"Verified {len(verified)} wheels from {args.source}. Receipt: {receipt}")
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        attempt["error"] = str(error)
        print(error, file=sys.stderr)
    finally:
        with Path(".build_attempts.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps(attempt), file=stream)
    return attempt["code"]


if __name__ == "__main__":
    raise SystemExit(main())
