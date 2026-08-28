from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import json
from typing import Any, Protocol
from urllib import request
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit


class ResponsesProxyError(Exception):
    def __init__(self, detail: str, *, status_code: int = 502, category: str = "upstream_network_error") -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.category = category


@dataclass
class ResponsesProxyUpstream:
    status_code: int
    headers: dict[str, str]
    chunks: Iterator[bytes]


class ResponsesProxyTransport(Protocol):
    def open(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: int,
    ) -> ResponsesProxyUpstream: ...


class UrllibResponsesProxyTransport:
    def open(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: int,
    ) -> ResponsesProxyUpstream:
        upstream_request = request.Request(
            url,
            method="POST",
            headers=headers,
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        )
        try:
            response = request.urlopen(upstream_request, timeout=timeout)
        except HTTPError as exc:
            category = "upstream_rate_limited" if exc.code == 429 else "upstream_request_rejected"
            if exc.code >= 500:
                category = "upstream_server_error"
            raise ResponsesProxyError("上游 Responses 请求失败", status_code=exc.code, category=category) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ResponsesProxyError("上游 Responses 服务暂时不可用") from exc

        def chunks() -> Iterator[bytes]:
            try:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        return
                    yield chunk
            finally:
                response.close()

        return ResponsesProxyUpstream(
            status_code=int(getattr(response, "status", 200)),
            headers={key.lower(): value for key, value in response.headers.items()},
            chunks=chunks(),
        )


default_responses_proxy_transport = UrllibResponsesProxyTransport()


def responses_url(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    path = parsed.path.rstrip("/")
    if not path.endswith("/responses"):
        path = f"{path}/responses"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def response_usage(payload: dict[str, Any]) -> dict[str, int | None]:
    response = payload.get("response") if isinstance(payload.get("response"), dict) else payload
    usage = response.get("usage") if isinstance(response, dict) else None
    if not isinstance(usage, dict):
        return {}
    prompt = usage.get("input_tokens", usage.get("prompt_tokens"))
    completion = usage.get("output_tokens", usage.get("completion_tokens"))
    total = usage.get("total_tokens")
    return {
        "prompt_tokens": prompt if isinstance(prompt, int) else None,
        "completion_tokens": completion if isinstance(completion, int) else None,
        "total_tokens": total if isinstance(total, int) else None,
    }
