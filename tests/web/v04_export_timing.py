"""Time rendering and resource teardown separately on fresh synthetic reports."""
from contextlib import ExitStack, contextmanager
from functools import wraps
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipFile
from io import BytesIO

from threading import Event

from playwright.sync_api import Browser, BrowserType, sync_playwright

sys.path[:0] = ["src", "tests"]
from conftest import app as fixture
from test_v03_branches import counts
from test_v04_illustrations import pair
from test_v04_reports import command, mixed_chart
from test_v04_retention import seed
from data_kratos.read import _print
from data_kratos.read.api import report_export
from data_kratos.runtime.api import save_report


@contextmanager
def rendering_stages():
    timings = {}
    closed = Event()
    with ExitStack() as stack:
        def monitor(obj, method):
            original = getattr(obj, method)

            @wraps(original)
            def observed(*args, **kwargs):
                start = perf_counter()
                try:
                    return original(*args, **kwargs)
                finally:
                    timings[method] = round(1000 * (perf_counter() - start))

                    if method == "__exit__":
                        closed.set()

            stack.enter_context(patch.object(obj, method, observed))

        for owner, methods in ((type(sync_playwright()), ("__enter__", "__exit__")),
                               (BrowserType, ("launch",)), (Browser, ("new_page", "close")),
                               (_print, ("render_charts", "print_pdf"))):
            for method in methods:
                monitor(owner, method)
        yield timings
        assert closed.wait(40), "renderer teardown did not finish"


def measure(app, report, name, fmt):
    with rendering_stages() as timings:
        start = perf_counter()
        raw = report_export(app, report, fmt)["data"]
        elapsed = round(1000 * (perf_counter() - start))
    complete = round(1000 * (perf_counter() - start))
    figures = 2 if name == "pair" else 1
    if fmt == "zip":
        with ZipFile(BytesIO(raw)) as archive:
            assert archive.testzip() is None and len(archive.namelist()) == figures + 1
            text = archive.read("report.md").decode()
    elif fmt == "html":
        assert raw.count(b"data:image/png;base64,") == figures
        text = raw.decode()
    else:
        assert raw.startswith(b"%PDF") and raw.rstrip().endswith(b"%%EOF")
        text = None
    if text is not None:
        assert "不能证明因果" in text if name == "pair" else "ORD-0003" in text
    print(json.dumps(dict(name=name, fmt=fmt, ms=elapsed, complete=complete,
                          size=len(raw), **timings)), flush=True)


def run(root):
    app = fixture.__wrapped__(root / "data", root / "config")
    sid, _, answer = pair(app)
    reports = {"pair": save_report(app, command(app, sid, answer["answer_id"]))["report_id"]}
    sid, src, _ = seed(app)
    aid = mixed_chart(app, sid, src)
    reports["mixed"] = save_report(app, command(app, sid, aid, key="mixed"))["report_id"]
    before = counts(app)
    samples = [(key, fmt) for key in reports for fmt in ("html", "zip", "pdf")]
    for key, fmt in samples + samples[::-1]:
        measure(app, reports[key], key, fmt)
    assert before == counts(app)


if __name__ == "__main__":
    with TemporaryDirectory(dir=".runtime") as folder:
        run(Path(folder).resolve())
