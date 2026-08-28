from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import json
from typing import Any, Protocol
from urllib import request
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit


class ResponsesRelayError(Exception):
    def __init__(self, *, status_code: int = 502) -> None:
        super().__init__("Cloud Responses relay failed")
        self.status_code = status_code


@dataclass
class ResponsesRelayUpstream:
    status_code: int
    headers: dict[str, str]
    chunks: Iterator[bytes]


class ResponsesRelayTransport(Protocol):
    def open(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: int,
    ) -> ResponsesRelayUpstream: ...


class UrllibResponsesRelayTransport:
    def open(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: int,
    ) -> ResponsesRelayUpstream:
        upstream_request = request.Request(
            url,
            method="POST",
            headers=headers,
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        )
        try:
            response = request.urlopen(upstream_request, timeout=timeout)
        except HTTPError as exc:
            public_status = exc.code if exc.code in {400, 401, 403, 408, 409, 422, 429, 500, 502, 503, 504} else 502
            raise ResponsesRelayError(status_code=public_status) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ResponsesRelayError() from exc

        def chunks() -> Iterator[bytes]:
            try:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        return
                    yield chunk
            finally:
                response.close()

        return ResponsesRelayUpstream(
            status_code=int(getattr(response, "status", 200)),
            headers={key.lower(): value for key, value in response.headers.items()},
            chunks=chunks(),
        )


def cloud_responses_url(cloud_url: str) -> str:
    parsed = urlsplit(cloud_url.rstrip("/"))
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1"):
        path = f"{path}/v1"
    return urlunsplit((parsed.scheme, parsed.netloc, f"{path}/responses", "", ""))


default_responses_relay_transport = UrllibResponsesRelayTransport()

