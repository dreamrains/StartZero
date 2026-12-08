"""httpx 流式传输：实际网络只在这里出现。"""

from __future__ import annotations

import threading
from typing import Callable, Iterator

import httpx

from data_kratos.llm._wire import HttpStatusError, TransportError

TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=60.0, pool=10.0)
CANCELLED = "已取消：在途模型传输中止"
POLL_SECONDS = 0.2

_STATUS_KIND = {401: "auth_rejected", 403: "auth_rejected", 404: "model_unavailable",
                429: "rate_limited"}


def _status_kind(status: int) -> str:
    if status in _STATUS_KIND:
        return _STATUS_KIND[status]
    return "upstream_error" if status >= 500 else "http_error"


class HttpTransport:
    def send(self, url: str, body: bytes, headers: dict,
             cancelled: Callable[[], bool] | None = None) -> Iterator[bytes]:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=TIMEOUT) as client:
            if cancelled is None:
                yield from _stream(client, url, body, headers, None)
                return
            if cancelled():
                raise TransportError("cancelled", CANCELLED)
            stop = threading.Event()
            interrupted = threading.Event()
            # 看门线程从请求发出就在：等响应头期间没有响应可关，取消只能靠关闭连接来中止
            watcher = threading.Thread(target=_watch, args=(client, cancelled, stop, interrupted), daemon=True)
            watcher.start()
            try:
                # 数据分片只检查内存信号。持久取消和截止由同一个线程轮询。
                yield from _stream(client, url, body, headers, interrupted.is_set)
            finally:
                stop.set()
                watcher.join(timeout=5)


def _stream(client: httpx.Client, url: str, body: bytes, headers: dict,
            cancelled: Callable[[], bool] | None) -> Iterator[bytes]:
    try:
        with client.stream("POST", url, content=body, headers=headers) as response:
            if response.status_code != 200:
                snippet = response.read()[:300].decode("utf-8", "replace")
                raise HttpStatusError(response.status_code, _status_kind(response.status_code), snippet)
            if "text/event-stream" not in response.headers.get("content-type", ""):
                raise HttpStatusError(200, "protocol_error", "上游未返回事件流")
            for line in response.iter_lines():
                if cancelled is not None and cancelled():
                    raise TransportError("cancelled", CANCELLED)
                yield line
    except httpx.TimeoutException as error:
        raise TransportError("timeout", type(error).__name__) from error
    except httpx.HTTPError as error:
        if cancelled is not None and cancelled():
            raise TransportError("cancelled", CANCELLED) from error
        raise TransportError("network", type(error).__name__) from error
    except Exception as error:  # 连接被看门线程关闭时上游栈的异常形状不定：按实际取消收口，其余照常抛出
        if cancelled is not None and cancelled():
            raise TransportError("cancelled", CANCELLED) from error
        raise


def _watch(client: httpx.Client, cancelled: Callable[[], bool], stop: threading.Event,
           interrupted: threading.Event) -> None:
    """取消信号到达时关闭客户端：等响应头或读响应体的阻塞随之中断，由调用方按实际结果收口。"""
    while not stop.wait(POLL_SECONDS):
        if cancelled():
            interrupted.set()
            client.close()
            return
