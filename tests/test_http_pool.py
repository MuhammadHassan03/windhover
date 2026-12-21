"""Connection reuse across spoken requests (_http.KEEPALIVE_S, _http.warm)
and which hosts a session warms (Session._warm_connections)."""

import asyncio
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from freefall.config import Config
from freefall.providers import _http
from freefall.providers._http import warm as real_warm
from freefall.providers.anthropic import AnthropicProvider
from freefall.providers.base import Message
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.providers.openai_responses import OpenAIResponses
from freefall.server.session import HEADER, Session

URL = "https://openrouter.ai/api/v1"


@pytest.fixture
def heads(monkeypatch):
    """The real warm() over a mock transport; returns the requests it sent."""
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(404)

    c = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(_http, "warm", real_warm)
    monkeypatch.setattr(_http, "client", lambda base_url="": c)
    monkeypatch.setattr(_http, "_used", {})
    return seen


def test_pooled_client_keeps_idle_connections_past_a_pause():
    async def go():
        c = _http.client("https://example.invalid/v1")
        try:
            return c._transport._pool._keepalive_expiry
        finally:
            await _http.aclose_all()

    assert asyncio.run(go()) == _http.KEEPALIVE_S > 5


def test_warm_sends_one_head_with_no_key_or_body(heads):
    asyncio.run(_http.warm(URL))
    assert [(r.method, str(r.url)) for r in heads] == [("HEAD", URL)]
    assert "authorization" not in heads[0].headers and heads[0].content == b""


def test_warm_skips_local_servers_and_empty_urls(heads):
    for url in ("", "http://127.0.0.1:11434/v1", "http://localhost:1234/v1"):
        asyncio.run(_http.warm(url))
    assert heads == []


def test_warm_skips_a_connection_used_recently(heads):
    async def go():
        _http._used[URL] = asyncio.get_running_loop().time()
        await _http.warm(URL)

    asyncio.run(go())
    assert heads == []


def test_warm_leaves_errors_to_the_request(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("offline", request=request)

    c = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    monkeypatch.setattr(_http, "client", lambda base_url="": c)
    monkeypatch.setattr(_http, "_used", {})
    asyncio.run(real_warm(URL))  # no exception


def warmed(monkeypatch, **cfg):
    urls = []

    async def record(url):
        urls.append(url)

    monkeypatch.setattr(_http, "warm", record)
    asyncio.run(Session._warm_connections(SimpleNamespace(cfg=Config(**cfg))))
    return sorted(urls)


def test_session_warms_only_services_it_has_a_key_for(monkeypatch):
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    # The default decider is OpenAI's: without an OpenAI key it is never called, so never warmed.
    got = warmed(
        monkeypatch,
        provider="openrouter:anthropic/claude-haiku-5.5",
        decider="openai:gpt-6-luna",
        stt="openai:gpt-4o-mini-transcribe",
    )
    assert got == [URL]


def test_session_warms_a_structured_deciders_provider_and_speech_host(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    got = warmed(
        monkeypatch,
        provider="fake:demo",
        decider="structured:openrouter:google/gemini-3.5-flash-lite",
        stt="openai:gpt-4o-mini-transcribe",
    )
    assert got == ["https://api.openai.com/v1", URL]


SSE_HEAD = b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n"


async def _connections_for(make, events: bytes, *, ends: bool, calls: int = 3) -> tuple[int, list[str]]:
    """Run `calls` streams against a real loopback HTTP/1.1 server; returns
    how many connections it saw and the text of each reply."""
    seen = 0

    async def serve(reader, writer):
        nonlocal seen
        seen += 1
        try:
            while head := await reader.readuntil(b"\r\n\r\n"):
                n = next(int(h.split(b":")[1]) for h in head.lower().split(b"\r\n") if h.startswith(b"content-length"))
                await reader.readexactly(n)
                writer.write(SSE_HEAD + b"%x\r\n" % len(events) + events + b"\r\n" + (b"0\r\n\r\n" if ends else b""))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    provider = make(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1")
    texts = []
    try:
        for _ in range(calls):
            texts.append("".join([t async for t in provider.stream([Message("user", "hi")])]))
    finally:
        await _http.aclose_all()
        server.close()
    return seen, texts


def _responses(url):
    p = OpenAIResponses("m")
    p.api_key, p.base_url = "k", url
    return p


def _chat(url):
    return OpenAICompatibleProvider("m", "k", url)


def _anthropic(url):
    return AnthropicProvider("m", "k", url)


RESPONSES = (
    b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
    b'data: {"type":"response.completed","response":{}}\n\n'
)
CHAT = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
MESSAGES = (
    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"ok"}}\n\n'
    b'data: {"type":"message_stop"}\n\n'
)
STREAMS = pytest.mark.parametrize(
    "make,events",
    [(_responses, RESPONSES), (_chat, CHAT), (_anthropic, MESSAGES)],
    ids=["responses", "chat", "anthropic"],
)


@STREAMS
def test_consecutive_streams_share_one_connection(make, events):
    assert asyncio.run(_connections_for(make, events, ends=True)) == (1, ["ok"] * 3)


@STREAMS
def test_a_stream_the_server_never_ends_still_finishes_the_reply(make, events):
    async def go():
        t = asyncio.get_running_loop().time()
        got = await _connections_for(make, events, ends=False, calls=2)
        return got, asyncio.get_running_loop().time() - t

    (seen, texts), took = asyncio.run(go())
    assert (seen, texts) == (2, ["ok"] * 2)
    assert took < 3


def test_nothing_is_warmed_before_the_first_frame(monkeypatch):
    """session.create comes before the user accepts the recipients; the
    client's first frame comes after."""
    warmed = []
    monkeypatch.setattr(Session, "warm_connections", lambda self: warmed.append(1))

    async def go():
        s = Session(Config(provider="fake:demo", decider="fake", stt="fake", log_sessions=False))
        await s.create({"modes": ["dry-run"], "mode": "dry-run"})
        assert warmed == []
        buf = BytesIO()
        Image.new("RGB", (64, 48)).save(buf, "JPEG")
        for seq in (1, 2):
            s.media(HEADER.pack(1, float(seq), seq) + buf.getvalue())
        assert warmed == [1]

    asyncio.run(go())
