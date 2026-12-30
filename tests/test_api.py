"""2. mérföldkő: stream, időzítők, retry, usage, tool-delta tesztek (saját mock SSE szerver a szálon)."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ninsaba import api


class MockServer:
    """A teszten belül, egy szálon futó mock HTTP szerver (nincs gyerekfolyamat)."""

    def __init__(self):
        self.behaviors: list = []
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.requests.append({"path": self.path, "method": "GET"})
                self.send_response(200)
                body = b'{"data":[{"id":"m1"},{"id":"m2"}]}'
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                outer.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
                if not outer.behaviors:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                behavior = outer.behaviors.pop(0)
                behavior(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def server():
    s = MockServer()
    try:
        yield s
    finally:
        s.close()


def sse_behavior(events, *, done=True, delay=0.0, content_type="text/event-stream"):
    def _b(h):
        h.send_response(200)
        h.send_header("Content-Type", content_type)
        h.send_header("Connection", "close")
        h.end_headers()
        h.close_connection = True
        for ev in events:
            h.wfile.write(("data: " + json.dumps(ev) + "\n\n").encode("utf-8"))
            h.wfile.flush()
            if delay:
                time.sleep(delay)
        if done:
            h.wfile.write(b"data: [DONE]\n\n")
            h.wfile.flush()
    return _b


def status_behavior(code, body=b'{"error":{"message":"hiba"}}'):
    def _b(h):
        h.send_response(code)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)
    return _b


def silent_behavior(delay=1.0):
    def _b(h):
        time.sleep(delay)
        try:
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.end_headers()
        except Exception:
            pass
    return _b


def text_chunk(text):
    return {"choices": [{"delta": {"content": text}, "finish_reason": None}]}


def tool_chunk(index, *, id=None, name=None, args=None):
    fn = {}
    if name:
        fn["name"] = name
    if args:
        fn["arguments"] = args
    tc = {"index": index, "function": fn}
    if id:
        tc["id"] = id
    return {"choices": [{"delta": {"tool_calls": [tc]}, "finish_reason": None}]}


def base_kwargs(server, **over):
    kw = dict(
        api_key="sk-test",
        base_url=server.url,
        model="m1",
        messages=[{"role": "user", "content": "szia"}],
        max_retries=3,
        first_timeout_ms=3000,
        idle_timeout_ms=3000,
        sleep=lambda s: None,
    )
    kw.update(over)
    return kw


# --- usage / költség -------------------------------------------------------

def test_parse_usage_deepseek_and_openai_and_none():
    u = api.parse_usage({"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 80})
    assert (u.prompt_tokens, u.completion_tokens, u.cached_tokens) == (100, 20, 80)
    u2 = api.parse_usage({"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 5}})
    assert u2.cached_tokens == 5
    u3 = api.parse_usage({"prompt_tokens": 100, "completion_tokens": 20})
    assert u3.cached_tokens is None
    assert api.parse_usage(None) is None


def test_estimate_cost_requires_all_prices():
    u = api.Usage(prompt_tokens=1_000_000, completion_tokens=1_000_000, cached_tokens=500_000)
    assert api.estimate_cost(u, {}) is None
    assert api.estimate_cost(u, {"input_per_m": 1, "output_per_m": 2}) is None
    cost = api.estimate_cost(u, {"input_per_m": 1.0, "cached_per_m": 0.1, "output_per_m": 2.0})
    # 0.5M uncached * 1 + 0.5M cached * 0.1 + 1M out * 2 = 0.5 + 0.05 + 2 = 2.55
    assert cost == pytest.approx(2.55)
    assert api.estimate_cost(None, {"input_per_m": 1, "cached_per_m": 1, "output_per_m": 1}) is None


# --- stream ----------------------------------------------------------------

def test_stream_text_and_usage(server):
    usage = {"prompt_tokens": 12, "completion_tokens": 4, "prompt_cache_hit_tokens": 10}
    events = [text_chunk("Szia"), text_chunk(", világ"), {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage}]
    server.behaviors.append(sse_behavior(events))
    got = []
    res = api.stream_chat(**base_kwargs(server, on_text=got.append))
    assert res.text == "Szia, világ"
    assert got == ["Szia", ", világ"]
    assert res.finish_reason == "stop"
    assert res.usage.prompt_tokens == 12 and res.usage.cached_tokens == 10
    req = server.requests[0]
    assert req["path"] == "/chat/completions"
    assert req["body"]["stream"] is True
    assert req["body"]["model"] == "m1"
    assert req["headers"]["Authorization"] == "Bearer sk-test"


def test_stream_tool_deltas_assembled(server):
    events = [
        tool_chunk(0, id="call_1", name="read_file", args='{"pa'),
        tool_chunk(0, args='th": "x.py"}'),
        tool_chunk(1, id="call_2", name="bash", args='{"command": "ls"}'),
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    server.behaviors.append(sse_behavior(events))
    res = api.stream_chat(**base_kwargs(server))
    assert res.text == ""
    assert len(res.tool_calls) == 2
    assert res.tool_calls[0]["id"] == "call_1"
    assert res.tool_calls[0]["function"]["name"] == "read_file"
    assert res.tool_calls[0]["function"]["arguments"] == '{"path": "x.py"}'
    assert res.tool_calls[1]["function"]["name"] == "bash"
    assert res.finish_reason == "tool_calls"


def test_stream_retry_on_503_then_success(server):
    server.behaviors.append(status_behavior(503))
    server.behaviors.append(sse_behavior([text_chunk("ok")]))
    retries = []
    sleeps = []
    res = api.stream_chat(**base_kwargs(server, on_retry=lambda *a: retries.append(a), sleep=sleeps.append, max_retries=5))
    assert res.text == "ok"
    assert retries == [(2, 5, 2.0, False)]
    assert sleeps == [2.0]
    assert len(server.requests) == 2


def test_stream_402_stops_immediately(server):
    server.behaviors.append(status_behavior(402))
    retries = []
    with pytest.raises(api.APIError) as ei:
        api.stream_chat(**base_kwargs(server, on_retry=lambda *a: retries.append(a), sleep=lambda s: None))
    assert ei.value.status == 402
    assert ei.value.is_payment is True
    assert retries == []
    assert len(server.requests) == 1


def test_stream_401_no_retry(server):
    server.behaviors.append(status_behavior(401))
    with pytest.raises(api.APIError) as ei:
        api.stream_chat(**base_kwargs(server, sleep=lambda s: None))
    assert ei.value.status == 401 and ei.value.is_auth
    assert len(server.requests) == 1


def test_stream_first_token_timeout_is_retried(server):
    server.behaviors.append(silent_behavior(1.5))
    server.behaviors.append(sse_behavior([text_chunk("később")]))
    retries = []
    t0 = time.monotonic()
    res = api.stream_chat(
        **base_kwargs(server, first_timeout_ms=300, max_retries=3, on_retry=lambda *a: retries.append(a), sleep=lambda s: None)
    )
    elapsed = time.monotonic() - t0
    assert res.text == "később"
    assert len(retries) == 1 and retries[0][0] == 2
    assert elapsed < 3.0


def test_stream_idle_timeout_retried(server):
    # első chunk gyorsan, aztán csend
    def slow_stream(h):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Connection", "close")
        h.end_headers()
        h.close_connection = True
        h.wfile.write(("data: " + json.dumps(text_chunk("a")) + "\n\n").encode())
        h.wfile.flush()
        time.sleep(1.2)

    server.behaviors.append(slow_stream)
    server.behaviors.append(sse_behavior([text_chunk("b")]))
    retries = []
    got = []
    res = api.stream_chat(
        **base_kwargs(server, first_timeout_ms=2000, idle_timeout_ms=300, on_text=got.append, on_retry=lambda *a: retries.append(a), sleep=lambda s: None)
    )
    assert res.text == "b"
    assert len(retries) == 1
    # a részszöveg ("a") már kiment a képernyőre → a jelzés megmondja
    assert retries[0][3] is True


def test_stream_options_400_falls_back(server):
    server.behaviors.append(status_behavior(400, b'{"error":{"message":"unknown field: stream_options"}}'))
    server.behaviors.append(sse_behavior([text_chunk("ok")]))
    res = api.stream_chat(**base_kwargs(server, sleep=lambda s: None))
    assert res.text == "ok"
    assert "stream_options" in server.requests[0]["body"]
    assert "stream_options" not in server.requests[1]["body"]


def test_non_stream_json_response_accepted(server):
    body = json.dumps({
        "choices": [{"message": {"content": "egész válasz"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    }).encode()

    def json_b(h):
        h.send_response(200)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    server.behaviors.append(json_b)
    got = []
    res = api.stream_chat(**base_kwargs(server, on_text=got.append))
    assert res.text == "egész válasz"
    assert res.usage.prompt_tokens == 5
    assert got == ["egész válasz"]  # a nem-stream válasz is kiíródik a felületre


def test_retry_gives_up_after_max_attempts(server):
    for _ in range(3):
        server.behaviors.append(status_behavior(503))
    retries = []
    with pytest.raises(api.APIError) as ei:
        api.stream_chat(**base_kwargs(server, max_retries=3, on_retry=lambda *a: retries.append(a), sleep=lambda s: None))
    assert "3 próbálkozás" in str(ei.value) or "503" in str(ei.value)
    assert [r[0] for r in retries] == [2, 3]
    assert len(server.requests) == 3


def test_no_key_sends_no_authorization_header(server):
    server.behaviors.append(sse_behavior([text_chunk("ok")]))
    res = api.stream_chat(**base_kwargs(server, api_key=""))
    assert res.text == "ok"
    assert "Authorization" not in server.requests[0]["headers"]


def test_401_without_key_mentions_missing_key(server, monkeypatch):
    from ninsaba import i18n
    i18n.set_lang("en")
    server.behaviors.append(status_behavior(401))
    with pytest.raises(api.APIError) as ei:
        api.stream_chat(**base_kwargs(server, api_key="", sleep=lambda s: None))
    assert ei.value.status == 401
    assert "No API key" in str(ei.value)
    i18n.set_lang("en")


def test_connect_timeout_vs_first_timeout(monkeypatch):
    """A csatlakozás 15 mp-re vágva, de a válasz-fejléc olvasására az első-adat
    időzítője érvényes (nem a csatlakozási plafon)."""
    seen = {}
    calls = {}

    class FakeSock:
        def settimeout(self, t):
            calls["read_timeout"] = t

    class FakeConn:
        sock = FakeSock()

        def connect(self):
            pass

        def close(self):
            pass

    def fake_open(base_url, timeout):
        seen["connect_timeout"] = timeout
        return FakeConn(), "/chat/completions"

    monkeypatch.setattr(api, "_open_connection", fake_open)
    conn, path = api._connect_with_timeout("http://x", 60.0, 100.0, lambda: 100.5)
    assert seen["connect_timeout"] == 15.0
    assert calls["read_timeout"] == pytest.approx(59.5)
    assert path == "/chat/completions"


def test_partial_text_then_retry_success_only_success_in_result(server):
    def broken_stream(h):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Connection", "close")
        h.end_headers()
        h.close_connection = True
        h.wfile.write(("data: " + json.dumps(text_chunk("rész")) + "\n\n").encode())
        h.wfile.flush()
        time.sleep(1.0)  # csend → idle timeout

    server.behaviors.append(broken_stream)
    server.behaviors.append(sse_behavior([text_chunk("teljes")]))
    got = []
    retries = []
    res = api.stream_chat(
        **base_kwargs(
            server,
            idle_timeout_ms=250,
            on_text=got.append,
            on_retry=lambda *a: retries.append(a),
            sleep=lambda s: None,
        )
    )
    assert res.text == "teljes"
    assert got == ["rész", "teljes"]
    assert retries and retries[0][3] is True


def test_list_models_names_and_error_is_empty(monkeypatch):
    import urllib.error

    class _Resp:
        status = 200
        def read(self, n):
            return b'{"data":[{"id":"a"},{"id":"b"},{"x":1}]}'
        def __enter__(self): return self
        def __exit__(self, *a): return False

    seen = {}
    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        return _Resp()
    monkeypatch.setattr(api.urllib.request, "urlopen", fake_urlopen)
    assert api.list_models("https://api.deepseek.com", "sk-x") == ["a", "b"]
    assert seen["url"] == "https://api.deepseek.com/models"
    assert seen["auth"] == "Bearer sk-x"

    def err_urlopen(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
    monkeypatch.setattr(api.urllib.request, "urlopen", err_urlopen)
    assert api.list_models("https://api.deepseek.com", "sk-x") == []


@pytest.mark.parametrize("bad", ["api.openai.com/v1", "localhost:11434/v1", "foo"])
def test_probe_and_list_models_without_scheme_do_not_raise(monkeypatch, bad):
    """http:// nélküli cím: nem kivétel, hanem olvasható hibaüzenet / üres lista."""
    from ninsaba import i18n

    i18n.set_lang("en")
    called = []

    def boom(*a, **k):
        called.append(a)
        raise AssertionError("urlopen nem hívható sémás cím nélkül")

    monkeypatch.setattr(api.urllib.request, "urlopen", boom)
    try:
        ok, info = api.probe_models(bad, "sk-x")
        assert ok is False
        assert info.startswith("Invalid base_url")
        assert "http://" in info and "https://" in info
        assert api.list_models(bad, "sk-x") == []
        assert called == []  # a hálózatot el sem indítja
        # a címet nem egészítjük ki magunktól: marad, ahogy a felhasználó írta
        assert api._url(bad, "models").startswith(bad + "/")
    finally:
        i18n.set_lang("en")


def test_bad_base_url_message_is_localized(monkeypatch):
    from ninsaba import i18n

    i18n.set_lang("hu")
    try:
        ok, info = api.probe_models("foo")
        assert ok is False
        assert "Érvénytelen base_url" in info
    finally:
        i18n.set_lang("en")
