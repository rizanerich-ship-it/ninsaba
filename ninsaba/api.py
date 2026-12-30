"""API réteg — OpenAI-kompatibilis chat/completions (stream, SSE) + /models próba.

Időzítők: első adat (`stream_first_ms`), chunkok közti csend (`stream_idle_ms`).
Újrapróba: 429/5xx, hálózati hiba, csend → exponenciális backoff, látható
`on_retry(próbák, max, várakozás)` jelzéssel. 401/402/403/400 → azonnali hiba.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from . import __version__, i18n

USER_AGENT = f"ninsaba/{__version__} (+OpenAI-compatible)"

_RETRYABLE_HTTP = {408, 409, 429, 500, 502, 503, 504}
# Ezeknél AZONNAL megállunk, újrapróba nélkül
_FINAL_HTTP = {400, 401, 402, 403, 404, 422}


class APIError(RuntimeError):
    """API-hiba: HTTP-státusz (ha van) + olvasható üzenet."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

    @property
    def is_auth(self) -> bool:
        return self.status in (401, 403)

    @property
    def is_payment(self) -> bool:
        return self.status == 402


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int | None = None  # None = a szolgáltató nem adta meg

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class ChatResult:
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    usage: Usage | None = None
    raw_usage: dict[str, Any] | None = None
    status: int | None = None


def parse_usage(raw: Any) -> Usage | None:
    """Usage-parse: DeepSeek `prompt_cache_hit_tokens` vagy OpenAI `prompt_tokens_details.cached_tokens`.

    Ha egyik sincs, a cache-érték None (nem tippelünk).
    """
    if not isinstance(raw, dict):
        return None
    try:
        prompt_tokens = int(raw.get("prompt_tokens") or 0)
        completion_tokens = int(raw.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        return None
    cached: int | None = None
    if raw.get("prompt_cache_hit_tokens") is not None:
        try:
            cached = int(raw["prompt_cache_hit_tokens"])
        except (TypeError, ValueError):
            cached = None
    elif isinstance(raw.get("prompt_tokens_details"), dict):
        details = raw["prompt_tokens_details"]
        if details.get("cached_tokens") is not None:
            try:
                cached = int(details["cached_tokens"])
            except (TypeError, ValueError):
                cached = None
    return Usage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, cached_tokens=cached)


def _price(prices: Any, key: str) -> float | None:
    if not isinstance(prices, dict):
        return None
    try:
        value = float(prices.get(key))
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def estimate_cost(usage: Usage | None, prices: Any) -> float | None:
    """Becsült költség dollárban — csak ha mind a három ár meg van adva.

    `prices` = {"input_per_m", "cached_per_m", "output_per_m"} (USD / 1M token).
    Ha a cache-érték hiányzik, a teljes prompt a normál (cache nélküli) áron megy.
    """
    if usage is None:
        return None
    p_in = _price(prices, "input_per_m")
    p_cached = _price(prices, "cached_per_m")
    p_out = _price(prices, "output_per_m")
    if p_in is None or p_cached is None or p_out is None:
        return None
    cached = usage.cached_tokens or 0
    if cached > usage.prompt_tokens:
        cached = usage.prompt_tokens
    uncached = usage.prompt_tokens - cached
    return round(
        (uncached / 1_000_000) * p_in
        + (cached / 1_000_000) * p_cached
        + (usage.completion_tokens / 1_000_000) * p_out,
        6,
    )


def _url(base_url: str, path: str) -> str:
    base = base_url.strip().rstrip("/")
    return f"{base}/{path.lstrip('/')}"


def _has_http_scheme(base_url: str) -> bool:
    """http:// vagy https:// kezdetű-e a cím? (A címet NEM egészítjük ki.)"""
    try:
        return urllib.parse.urlsplit(_url(base_url, "")).scheme.lower() in ("http", "https")
    except ValueError:
        return False


# --- /models próba (a wizard használja) -------------------------------------

def probe_models(base_url: str, api_key: str = "", *, timeout: float = 10.0) -> tuple[bool, str]:
    """Egy gyors GET <base_url>/models próba: (siker, üzenet).

    A címet NEM módosítjuk (nincs /v1 hozzátoldás) — a felhasználó adja meg
    pontosan. Siker: HTTP 200 és JSON. Hiba: rövid, olvasható ok.
    """
    url = _url(base_url, "models")
    if not _has_http_scheme(base_url):
        return False, i18n.t("api.err_bad_base_url", url=repr(base_url))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        if api_key:
            req.add_header("Authorization", f"Bearer {api_key}")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2_000_000)
            if resp.status != 200:
                return False, f"HTTP {resp.status}"
            try:
                data = json.loads(body.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                return False, i18n.t("api.err_not_json")
            items = data.get("data") if isinstance(data, dict) else None
            n = len(items) if isinstance(items, list) else 0
            return True, str(n)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(300).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        msg = f"HTTP {e.code}"
        if detail:
            msg += f": {detail[:200]}"
        return False, msg
    except urllib.error.URLError as e:
        return False, i18n.t("api.err_unreachable", reason=e.reason)
    except Exception as e:  # noqa: BLE001 — a próba sosem törheti el a wizardot
        return False, str(e)


def list_models(base_url: str, api_key: str = "", *, timeout: float = 10.0) -> list[str]:
    """A szolgáltató modelljeinek NEVEI (GET <base_url>/models). Hiba → [].

    Ugyanaz a cím, mint a probe_models-nél (nem módosítjuk).
    """
    url = _url(base_url, "models")
    if not _has_http_scheme(base_url):
        return []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        if api_key:
            req.add_header("Authorization", f"Bearer {api_key}")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return []
            data = json.loads(resp.read(2_000_000).decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 — a lista hiánya nem hiba, csak nincs választó
        return []
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [str(it.get("id")) for it in items if isinstance(it, dict) and it.get("id")]


# --- SSE feldolgozás --------------------------------------------------------

def _error_detail(body: bytes) -> str:
    text = body.decode("utf-8", errors="replace").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or err.get("type")
                if msg:
                    return str(msg)[:400]
            if isinstance(err, str):
                return err[:400]
            if data.get("message"):
                return str(data["message"])[:400]
    except json.JSONDecodeError:
        pass
    return text[:400]


def _merge_tool_delta(acc: dict[int, dict[str, Any]], tc: dict[str, Any]) -> None:
    idx = tc.get("index", 0)
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        idx = 0
    slot = acc.setdefault(
        idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
    )
    if tc.get("id"):
        slot["id"] = str(tc["id"])
    if tc.get("type"):
        slot["type"] = str(tc["type"])
    fn = tc.get("function") or {}
    if isinstance(fn, dict):
        if fn.get("name") and not slot["function"]["name"]:
            slot["function"]["name"] = str(fn["name"])
        if fn.get("arguments"):
            slot["function"]["arguments"] += str(fn["arguments"])


def _consume_json_response(data: dict[str, Any]) -> ChatResult:
    """Nem-stream válasz (vagy olyan szerver, ami stream=True-ra is JSON-t ad)."""
    choices = data.get("choices") or []
    if not choices:
        raise APIError(i18n.t("api.err_empty_choices", body=json.dumps(data, ensure_ascii=False)[:300]), status=200)
    msg = choices[0].get("message") or {}
    text = msg.get("content") or ""
    tool_calls = list(msg.get("tool_calls") or [])
    raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
    return ChatResult(
        text=str(text),
        tool_calls=tool_calls,
        finish_reason=choices[0].get("finish_reason"),
        usage=parse_usage(raw_usage),
        raw_usage=raw_usage,
    )


def _consume_sse(
    resp: Any,
    *,
    first_timeout: float,
    idle_timeout: float,
    on_text: Callable[[str], None] | None,
    started: float,
    clock: Callable[[], float],
) -> ChatResult:
    """Egy SSE válasz feldolgozása. Timeout: első adat / csend."""
    text_parts: list[str] = []
    tool_acc: dict[int, dict[str, Any]] = {}
    finish_reason: str | None = None
    raw_usage: dict[str, Any] | None = None
    got_first = False
    sock = getattr(getattr(resp, "fp", None), "raw", None)
    sock = getattr(sock, "_sock", None) if sock is not None else None

    while True:
        if sock is not None:
            now = clock()
            if not got_first:
                remaining = first_timeout - (now - started)
                if remaining <= 0:
                    raise TimeoutError(i18n.t("api.err_first_data_timeout"))
                sock.settimeout(max(0.05, remaining))
            else:
                sock.settimeout(max(0.05, idle_timeout))
        line = resp.readline()
        if not line:
            break
        line_str = line.decode("utf-8", errors="replace").strip() if isinstance(line, bytes) else str(line).strip()
        if not line_str:
            continue
        if line_str.startswith(":"):
            continue  # SSE megjegyzés / keepalive
        if not line_str.startswith("data:"):
            continue
        payload = line_str[5:].strip()
        if payload == "[DONE]":
            break
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue
        if isinstance(chunk.get("usage"), dict):
            raw_usage = chunk["usage"]
        choices = chunk.get("choices") or []
        if not choices:
            continue
        choice = choices[0] if isinstance(choices[0], dict) else {}
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            delta = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        if delta:
            got_first = True
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                text_parts.append(piece)
                if on_text is not None:
                    on_text(piece)
            for tc in delta.get("tool_calls") or []:
                if isinstance(tc, dict):
                    got_first = True
                    _merge_tool_delta(tool_acc, tc)

    tool_calls = [tool_acc[i] for i in sorted(tool_acc)]
    return ChatResult(
        text="".join(text_parts),
        tool_calls=tool_calls,
        finish_reason=finish_reason,
        usage=parse_usage(raw_usage),
        raw_usage=raw_usage,
    )


def _open_connection(base_url: str, timeout: float) -> tuple[http.client.HTTPConnection, str]:
    url = _url(base_url, "chat/completions")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname or "", parts.port or 443, timeout=timeout, context=ssl.create_default_context()
        )
    elif parts.scheme == "http":
        conn = http.client.HTTPConnection(parts.hostname or "", parts.port or 80, timeout=timeout)
    else:
        raise APIError(i18n.t("api.err_bad_base_url", url=repr(base_url)))
    path = parts.path or "/chat/completions"
    if parts.query:
        path += "?" + parts.query
    return conn, path


class _RetryableStreamError(Exception):
    """Átmeneti hiba, ami után újrapróbálkozunk."""


def _connect_with_timeout(
    base_url: str,
    first_timeout: float,
    started: float,
    clock: Callable[[], float],
) -> tuple[http.client.HTTPConnection, str]:
    """Csatlakozás (max 15 mp), majd a válasz-fejléc olvasására az ELSŐ ADAT
    időzítője érvényes (nem a csatlakozási plafon).

    Lassú, de élő szerver (pl. Ollama nagy modell betöltésekor) így nem esik el.
    """
    conn, path = _open_connection(base_url, timeout=min(15.0, first_timeout))
    conn.connect()
    remaining = first_timeout - (clock() - started)
    if remaining <= 0:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        raise TimeoutError(i18n.t("api.err_first_data_timeout"))
    sock = getattr(conn, "sock", None)
    if sock is not None:
        sock.settimeout(max(0.05, remaining))
    return conn, path


def stream_chat(
    *,
    api_key: str,
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.2,
    max_tokens: int = 8192,
    tool_choice: str | dict[str, Any] | None = "auto",
    first_timeout_ms: int = 60_000,
    idle_timeout_ms: int = 90_000,
    max_retries: int = 5,
    include_usage: bool = True,
    on_text: Callable[[str], None] | None = None,
    on_retry: Callable[[int, int, float, bool], None] | None = None,
    on_step: Callable[[str], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> ChatResult:
    """Streamelt chat-hívás, időzítőkkel és látható újrapróbákkal.

    on_text(chunk) — a streamelt szövegdarabok
    on_retry(próba_száma, max_próbák, várakozás_másodperc, részszöveg_volt) — újrapróba előtt
    on_step("first"/"idle"/"connected") — finom állapot-jelzés (opcionális)
    """
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if tools:
        body["tools"] = tools
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
    if include_usage:
        body["stream_options"] = {"include_usage": True}

    first_timeout = max(0.1, first_timeout_ms / 1000.0)
    idle_timeout = max(0.1, idle_timeout_ms / 1000.0)
    attempts = max(1, int(max_retries))
    last_error: Exception | None = None
    use_stream_options = include_usage

    for attempt in range(1, attempts + 1):
        payload = dict(body)
        if not use_stream_options:
            payload.pop("stream_options", None)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn = None
        started = clock()
        retryable = False
        emitted = False  # ebben a próbában már ment ki szöveg a képernyőre?

        def _emit(chunk: str) -> None:
            nonlocal emitted
            emitted = True
            if on_text is not None:
                on_text(chunk)

        try:
            conn, path = _connect_with_timeout(base_url, first_timeout, started, clock)
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "User-Agent": USER_AGENT,
            }
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            conn.request("POST", path, body=data, headers=headers)
            if on_step:
                on_step("connected")
            resp = conn.getresponse()
            if resp.status != 200:
                err_body = resp.read(100_000)
                detail = _error_detail(err_body)
                msg = f"API HTTP {resp.status}: {detail}"
                if resp.status == 401 and not api_key:
                    msg += f" ({i18n.t('api.auth_no_key')})"
                # Egyes szolgáltatók nem ismerik a stream_options-t: próbáljuk nélküle
                if resp.status == 400 and use_stream_options and "stream_options" in detail:
                    use_stream_options = False
                    retryable = True
                    last_error = APIError(msg, status=400)
                elif resp.status in _RETRYABLE_HTTP:
                    retryable = True
                    last_error = APIError(msg, status=resp.status)
                else:
                    # 400/401/402/403/404/422 → azonnali, végleges hiba
                    raise APIError(msg, status=resp.status)
            else:
                ctype = (resp.getheader("Content-Type") or "").lower()
                if "text/event-stream" in ctype:
                    result = _consume_sse(
                        resp,
                        first_timeout=first_timeout,
                        idle_timeout=idle_timeout,
                        on_text=_emit if on_text is not None else None,
                        started=started,
                        clock=clock,
                    )
                else:
                    raw = resp.read(5_000_000).decode("utf-8", errors="replace")
                    try:
                        parsed = json.loads(raw)
                    except json.JSONDecodeError:
                        raise _RetryableStreamError(i18n.t("api.err_response_not_json", raw=repr(raw[:200])))
                    result = _consume_json_response(parsed)
                    # a nem-stream választ is leadjuk a felületnek (a streamelt út már megtette)
                    if result.text and on_text is not None and not emitted:
                        _emit(result.text)
                result.status = resp.status
                return result
        except APIError:
            raise
        except (socket.timeout, TimeoutError) as exc:
            retryable = True
            last_error = exc
        except (http.client.HTTPException, OSError, _RetryableStreamError) as exc:
            retryable = True
            last_error = exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

        if not retryable:
            break
        if attempt >= attempts:
            break
        wait = min(30.0, 2.0 * (2 ** (attempt - 1)))  # 2, 4, 8, 16, 30…
        if on_retry:
            on_retry(attempt + 1, attempts, wait, emitted)
        sleep(wait)

    if isinstance(last_error, APIError):
        raise last_error
    reason = str(last_error) if last_error else i18n.t("api.err_unknown")
    raise APIError(i18n.t("api.err_request_failed", attempts=attempts, reason=reason))
