"""Generate the design tokens of the exported report from the prototype's tokens.css.

The prototype's assets/tokens.css is the single source of the design tokens. This script copies the shared
tokens and the light theme of palette b into src/data_kratos/read/_report_tokens.py, which the HTML and PDF
export use verbatim. Run it after changing tokens.css; tests/test_v04_exports.py checks that the file is current.
"""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
TOKENS = ROOT / "docs/design/prototypes/v0.3-web-v2/assets/tokens.css"
TARGET = ROOT / "src/data_kratos/read/_report_tokens.py"
SELECTORS = (":root", ':root[data-palette="b"][data-theme="light"]')


def tokens() -> str:
    """One :root rule holding the shared tokens followed by the light theme of palette b."""
    source = re.sub(r"/\*.*?\*/", "", TOKENS.read_text(encoding="utf-8"), flags=re.S)
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", source)
    lines, seen = [], set()
    for selector in SELECTORS:
        body = next((body for names, body in rules if selector in [n.strip() for n in names.split(",")]), None)
        if body is None:
            raise ValueError(f"{TOKENS} 缺少 {selector}")
        for item in body.split(";"):
            item = " ".join(item.split())  # a font stack runs over two lines in the source
            name = item.split(":", 1)[0].strip()
            if item and name.startswith("--") and name not in seen:
                seen.add(name)
                lines.append("  " + item + ";")
    return ":root {\n" + "\n".join(lines) + "\n}"


def render() -> str:
    return ('"""由 scripts/build_report_style.py 生成，请勿手改。来源：docs/design/prototypes/v0.3-web-v2/assets/tokens.css"""\n\n'
            'TOKENS = """' + tokens() + '"""\n')


if __name__ == "__main__":
    TARGET.write_text(render(), encoding="utf-8", newline="\n")
    print(f"written {TARGET.relative_to(ROOT)} ({tokens().count(chr(10)) - 1} tokens)")
