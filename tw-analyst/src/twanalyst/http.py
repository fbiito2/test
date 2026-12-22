"""共用 HTTP 客戶端：固定 User-Agent、逾時、每個主機的最小請求間隔、可重試錯誤的退避重試。"""

from __future__ import annotations

import time
from typing import Callable, Iterable
from urllib.parse import urlsplit

import requests

# 520–525 是 Cloudflare 回報它與來源主機之間的錯誤（例如 2026-12-09 櫃買中心 OpenAPI 曾回 525，
# 十幾秒後再請求就正常），視為暫時性錯誤重試。
RETRY_STATUSES = (429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525)


class HttpError(RuntimeError):
    def __init__(self, url: str, status: int | None, message: str):
        super().__init__(f"HTTP {status} {url}: {message}")
        self.url = url
        self.status = status
        self.message = message


class HttpClient:
    def __init__(self, user_agent: str, timeout: tuple[float, float] = (10, 60),
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 session: requests.Session | None = None,
                 max_retries: int = 4, backoff_base: float = 5.0):
        self.session = session or requests.Session()
        # User-Agent 以 requests 預設值開頭、再加上工具名稱（照實寫，不假裝成瀏覽器）。這個寫法是 2026-12 初為了 FRED 定的
        # （當時它對開頭不認得的 User-Agent 不回應）；2026-12-21 起已經不向 FRED 取資料，其他來源用這個寫法都正常。
        self.session.headers["User-Agent"] = f"{requests.utils.default_user_agent()} {user_agent}".strip()
        self.timeout = timeout
        self.sleep = sleep
        self.clock = clock
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self._min_interval: dict[str, float] = {}
        self._last_request: dict[str, float] = {}

    def set_min_interval(self, host: str, seconds: float) -> None:
        self._min_interval[host] = float(seconds)

    def _throttle(self, host: str) -> None:
        gap = self._min_interval.get(host, 0.0)
        last = self._last_request.get(host)
        if gap and last is not None:
            wait = gap - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last_request[host] = self.clock()

    def get(self, url: str, params: dict | None = None, headers: dict | None = None,
            retry_statuses: Iterable[int] = RETRY_STATUSES,
            max_retries: int | None = None,
            timeout: tuple[float, float] | None = None,
            backoff_base: float | None = None) -> requests.Response:
        """GET；只對 retry_statuses 與連線錯誤重試，其他 4xx/5xx 直接拋出 HttpError。
        重試用盡時：最後一次是 HTTP 錯誤就帶該狀態碼，連線錯誤則 status 為 None。
        timeout（連線, 讀取）與 backoff_base 不給就用建立時的設定；個別來源可以另外放寬
        （例如 GDELT 的 TLS 交握要將近 10 秒，而 HTTPS 的交握算在連線逾時裡）。"""
        host = urlsplit(url).hostname or ""
        retry_statuses = set(retry_statuses)
        retries = self.max_retries if max_retries is None else max_retries
        base = self.backoff_base if backoff_base is None else backoff_base
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            self._throttle(host)
            try:
                resp = self.session.get(url, params=params, headers=headers, timeout=timeout or self.timeout)
            except (requests.ConnectionError, requests.Timeout) as e:
                last_error = e
                if attempt < retries:
                    self.sleep(base * (2 ** attempt))
                    continue
                raise HttpError(url, None, f"連線失敗：{type(e).__name__}: {e}") from e
            if resp.status_code < 400:
                return resp
            body = (resp.text or "")[:300].strip()
            if resp.status_code in retry_statuses and attempt < retries:
                wait = base * (2 ** attempt)
                ra = resp.headers.get("Retry-After")
                if ra and ra.strip().isdigit():
                    wait = max(wait, float(ra.strip()))
                last_error = HttpError(url, resp.status_code, body)
                self.sleep(wait)
                continue
            raise HttpError(url, resp.status_code, body)
        raise HttpError(url, None, f"重試後仍失敗：{last_error}")
