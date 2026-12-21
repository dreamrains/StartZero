"""Copy a built Next.js export into the Python package with a content manifest."""

from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
EXPORT = ROOT / "web/out"
PACKAGE = ROOT / "src/data_kratos/clients/web_export"


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = set()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key in ("src", "href") and value and value.startswith("/_next/"):
                self.references.add(value.lstrip("/"))


def main():
    names = ["index.html", "icons.svg", "lucide-LICENSE.txt"]
    names.extend(file.relative_to(EXPORT).as_posix() for file in (EXPORT / "_next/static").rglob("*")
                 if file.is_file() and file.suffix in {".css", ".js", ".woff2", ".woff", ".ttf"})
    files = {name: (EXPORT / name).read_bytes() for name in sorted(names)}
    files["katex-LICENSE.txt"] = (ROOT / "web/node_modules/katex/LICENSE").read_bytes()
    page = Assets()
    page.feed(files["index.html"].decode())
    if not page.references or not page.references <= files.keys():
        raise ValueError(f"The static export is incomplete: {sorted(page.references - files.keys())}")
    manifest = PACKAGE / "manifest.json"
    previous = json.loads(manifest.read_bytes()) if manifest.is_file() else {}
    for name, data in files.items():
        target = PACKAGE / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for name in previous.keys() - files.keys():
        relative = PurePosixPath(name)
        if relative.parts[:2] == ("_next", "static") and ".." not in relative.parts:
            (PACKAGE / relative).unlink(missing_ok=True)
    checksums = {name: sha256(data).hexdigest() for name, data in files.items()}
    manifest.write_text(json.dumps(checksums, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
