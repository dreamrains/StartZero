"""本机启动入口与实例访问资格，仅存在于当前服务进程。"""

from secrets import compare_digest, token_urlsafe
from threading import Lock
from time import monotonic

HEADER = "X-Kratos-Access"
EXCHANGE = "/api/access/exchange"
ENTRY_SECONDS = 120


class BrowserAccess:
    def __init__(self, host):
        self.host = host
        self.origin = f"http://{host}"
        self._access = token_urlsafe(32)
        self._entry = ""
        self._expires = 0.0
        self._lock = Lock()

    def entry_url(self):
        with self._lock:
            self._entry = token_urlsafe(32)
            self._expires = monotonic() + ENTRY_SECONDS
            return f"{self.origin}/#entry={self._entry}"

    def same_origin(self, headers):
        return (headers.get_all("Origin") in (None, [self.origin])
                and headers.get_all("Sec-Fetch-Site") in (None, ["same-origin"]))

    def admitted(self, headers):
        values = headers.get_all(HEADER, [])
        return self.same_origin(headers) and len(values) == 1 and _matches(values[0], self._access)

    def exchange(self, entry):
        with self._lock:
            if monotonic() >= self._expires or not _matches(entry, self._entry):
                return None
            self._entry = ""
            self._expires = 0.0
            return self._access


def _matches(presented, stored):
    return (isinstance(presented, str) and presented.isascii() and bool(stored)
            and compare_digest(presented, stored))
