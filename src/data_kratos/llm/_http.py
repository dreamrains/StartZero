"""httpx 流式传输：实际网络只在这里出现。"""

from __future__ import annotations

from typing import Iterator

import httpx

from data_kratos.llm._wire import HttpStatusError, TransportError

TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=60.0, pool=10.0)

_STATUS_KIND = {401: "auth_rejected", 403: "auth_rejected", 404: "model_unavailable",
                429: "rate_limited"}


def _status_kind(status: int) -> str:
    if status in _STATUS_KIND:
        return _STATUS_KIND[status]
    return "upstream_error" if status >= 500 else "http_error"


class HttpTransport:
    def send(self, url: str, body: bytes, headers: dict) -> Iterator[bytes]:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=TIMEOUT) as client:
            try:
                with client.stream("POST", url, content=body, headers=headers) as response:
                    if response.status_code != 200:
                        snippet = response.read()[:300].decode("utf-8", "replace")
                        raise HttpStatusError(response.status_code, _status_kind(response.status_code),
                                              snippet)
                    if "text/event-stream" not in response.headers.get("content-type", ""):
                        raise HttpStatusError(200, "protocol_error", "上游未返回事件流")
                    yield from response.iter_lines()
            except httpx.TimeoutException as error:
                raise TransportError("timeout", type(error).__name__) from error
            except httpx.HTTPError as error:
                raise TransportError("network", type(error).__name__) from error
