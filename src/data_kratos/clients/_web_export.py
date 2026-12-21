"""Serve the packaged Next.js export through the same loopback origin as the API."""

from hashlib import sha256
import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parent / "web_export"
_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}


def resource_path(path: str) -> bool:
    return path.startswith("/_next/static/") or path in ("/icons.svg", "/lucide-LICENSE.txt", "/katex-LICENSE.txt")


def _manifest() -> dict[str, str]:
    try:
        return json.loads((_ROOT / "manifest.json").read_bytes())
    except (OSError, ValueError):
        return {}


def resource(path: str):
    name = "index.html" if path == "/" else path[1:]
    expected = _manifest().get(name)
    if expected:
        target = _ROOT / name
        try:
            data = target.read_bytes()
            if sha256(data).hexdigest() == expected:
                return 200, data, {"Content-Type": _TYPES[target.suffix]}
        except (OSError, KeyError):
            pass
        return 500, {"error": "web_export_corrupt"}, {}
    if path == "/":
        return 503, b"<!doctype html><title>StartZero</title><p>Web build is missing.</p>", {
            "Content-Type": _TYPES[".html"]}
    return 404, {"error": "web_asset_not_found"}, {}
