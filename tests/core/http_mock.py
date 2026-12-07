"""Lightweight async HTTP mock replacing aioresponses for aiohttp 3.14 compatibility."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import aiohttp


class _FakeStreamContent:
    """Minimal mock aiohttp.StreamReader yielding raw chunks."""

    def __init__(self, chunks: Sequence[bytes | str]) -> None:
        self._chunks = list(chunks)

    async def iter_any(self) -> AsyncIterator[bytes]:
        """Yield each mocked chunk as bytes."""
        for chunk in self._chunks:
            yield chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8")

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self.iter_any()


@dataclass
class FakeHTTPResponse:
    """Minimal mock aiohttp response."""

    status: int = 200
    payload: Any = None
    body_text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    stream_chunks: Sequence[bytes | str] | None = None

    @property
    def content_type(self) -> str:
        """Return response content-type from headers."""
        for k, v in self.headers.items():
            if k.lower() == "content-type":
                return v.split(";", 1)[0].strip().lower()
        return ""

    @property
    def content(self) -> _FakeStreamContent:
        """Return async chunk stream for SSE or streaming reads."""
        if self.stream_chunks is not None:
            return _FakeStreamContent(self.stream_chunks)
        if self.body_text:
            return _FakeStreamContent([self.body_text])
        if self.payload is not None:
            return _FakeStreamContent([json.dumps(self.payload)])
        return _FakeStreamContent([])

    async def json(self) -> Any:
        """Return parsed JSON payload."""
        if self.payload is not None:
            return self.payload
        return json.loads(self.body_text)

    async def text(self) -> str:
        """Return response body as text."""
        if self.body_text:
            return self.body_text
        return json.dumps(self.payload or {})


class _ResponseContext:
    def __init__(self, result: FakeHTTPResponse | Exception) -> None:
        self._result = result

    async def __aenter__(self) -> FakeHTTPResponse:
        if isinstance(self._result, Exception):
            raise self._result
        return self._result

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeClientSession:
    """Drop-in test stub implementing aiohttp.ClientSession.get/post."""

    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], deque[tuple[FakeHTTPResponse | Exception, bool]]] = {}
        self.requests: list[tuple[str, str, dict[str, Any]]] = []

    def add_get(
        self,
        url: str,
        *,
        status: int = 200,
        payload: Any = None,
        body_text: str = "",
        headers: dict[str, str] | None = None,
        stream_chunks: Sequence[bytes | str] | None = None,
        exc: Exception | None = None,
        repeat: bool = False,
    ) -> None:
        """Register a mocked GET response for an exact base URL."""
        res_headers = dict(headers or {})
        if stream_chunks is not None and not any(
            k.lower() == "content-type" for k in res_headers
        ):
            res_headers["Content-Type"] = "text/event-stream"
        res: FakeHTTPResponse | Exception = exc or FakeHTTPResponse(
            status=status,
            payload=payload,
            body_text=body_text,
            headers=res_headers,
            stream_chunks=stream_chunks,
        )
        self._routes.setdefault(("GET", url), deque()).append((res, repeat))

    def add_post(
        self,
        url: str,
        *,
        status: int = 200,
        payload: Any = None,
        body_text: str = "",
        headers: dict[str, str] | None = None,
        stream_chunks: Sequence[bytes | str] | None = None,
        exc: Exception | None = None,
        repeat: bool = False,
    ) -> None:
        """Register a mocked POST response for an exact base URL."""
        res_headers = dict(headers or {})
        if stream_chunks is not None and not any(
            k.lower() == "content-type" for k in res_headers
        ):
            res_headers["Content-Type"] = "text/event-stream"
        res: FakeHTTPResponse | Exception = exc or FakeHTTPResponse(
            status=status,
            payload=payload,
            body_text=body_text,
            headers=res_headers,
            stream_chunks=stream_chunks,
        )
        self._routes.setdefault(("POST", url), deque()).append((res, repeat))

    def add_sse_post(
        self,
        url: str,
        events: Sequence[dict[str, Any] | str],
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        repeat: bool = False,
    ) -> None:
        """Register a mocked SSE POST response from structured dicts or raw SSE lines."""
        chunks: list[str] = []
        for ev in events:
            if isinstance(ev, dict):
                chunks.append(f"data: {json.dumps(ev)}\n\n")
            else:
                chunks.append(ev)
        self.add_post(
            url,
            status=status,
            headers=headers,
            stream_chunks=chunks,
            repeat=repeat,
        )

    def get(self, url: str, **kwargs: Any) -> _ResponseContext:
        """Handle mocked GET request."""
        return self._dispatch("GET", url, kwargs)

    def post(self, url: str, **kwargs: Any) -> _ResponseContext:
        """Handle mocked POST request."""
        return self._dispatch("POST", url, kwargs)

    def _dispatch(
        self, method: str, url: str, kwargs: dict[str, Any]
    ) -> _ResponseContext:
        self.requests.append((method, url, kwargs))
        queue = self._routes.get((method, url))
        if not queue:
            return _ResponseContext(FakeHTTPResponse(status=404, payload={}))
        result, repeat = queue[0]
        if not repeat:
            queue.popleft()
        return _ResponseContext(result)

    def as_aiohttp_session(self) -> aiohttp.ClientSession:
        """Cast self to aiohttp.ClientSession for strict type checkers."""
        return cast(aiohttp.ClientSession, self)
