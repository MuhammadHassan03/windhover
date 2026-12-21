"""plan_early (server/ahead.py): the model is asked before push to talk is
released, and its reply is used only for exactly the same request."""

import asyncio
import json

import pytest

from freefall.config import CWD_CONFIG_UNTRUSTED, Config
from freefall.providers.fake import FakeProvider
from test_early_stt import CountingSTT, quiet, voiced
from test_server import HEADER, ack, client, frame, send, until

SCRIPT = 'click 4 6\ndone "ok"\n'


def setup(monkeypatch, stt, **provider):
    """Every planner the session builds, in order, and the calls each got."""
    built = []

    def make(*_):
        built.append(FakeProvider(script=provider.pop("script", SCRIPT), **provider))
        return built[-1]

    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **kw: stt)
    monkeypatch.setattr("freefall.server.session.get_provider", make)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    return built


def calls(built):
    return sum(len(p.calls) for p in built)


async def speak(ws, s, *chunks, plan_early=True):
    s.cfg.stt_early, s.cfg.plan_early, s.cfg.provider = "on", plan_early, "openrouter:test/planner"
    seq = 1
    for chunk in chunks:
        for i in range(0, len(chunk), 960):
            await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
            seq += 1
    await asyncio.sleep(0.3)


async def quiet_client(ws):
    """Nothing about a task or a command reached the client."""
    seen = []
    while True:
        try:
            seen.append(json.loads(await asyncio.wait_for(ws.recv(), 0.2))["type"])
        except TimeoutError:
            break
    assert not {"task.updated", "computer.commands", "confirm.request", "computer.label.updated"} & set(seen), seen


def test_off_by_default_and_not_a_cloned_repos_choice():
    assert Config().plan_early is False
    assert "plan_early" in CWD_CONFIG_UNTRUSTED


@pytest.mark.parametrize(("early", "before"), [(True, 1), (False, 0)])
def test_the_reply_is_ready_at_release_and_nothing_ran_before(monkeypatch, early, before):
    built = setup(monkeypatch, CountingSTT(text="click the blue thing"))

    async def run():
        async with client() as (ws, s):
            await speak(ws, s, voiced(600), quiet(400), plan_early=early)
            assert calls(built) == before
            assert not s.tasks.list() and s.job is None
            await quiet_client(ws)
            await send(ws, "input.audio.end")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 4 6"
            assert calls(built) == 1  # not asked again
            await ack(ws, c)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, c)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_a_newer_capture_of_the_same_screen_still_counts_but_a_change_does_not(monkeypatch):
    for color, asked in (("white", 1), ("red", 2)):
        built = setup(monkeypatch, CountingSTT(text="click the blue thing"))

        async def run(color=color, asked=asked, built=built):
            async with client() as (ws, s):
                await ws.send(frame(18, "white"))
                await speak(ws, s, voiced(600), quiet(400))
                assert calls(built) == 1
                await ws.send(frame(19, color))
                await asyncio.sleep(0.05)
                await send(ws, "input.audio.end")
                c = (await until(ws, "computer.commands"))["cmds"][0]
                assert c["line"] == "click 4 6" and calls(built) == asked
                assert c["seq"] == 19  # acts on the newest frame either way

        asyncio.run(run())


def test_going_on_talking_throws_the_early_plan_away(monkeypatch):
    stt = CountingSTT(text="delete the file")
    built = setup(monkeypatch, stt, first_token_s=30)

    async def run():
        async with client() as (ws, s):
            await speak(ws, s, voiced(600), quiet(400))
            first = s.ahead
            assert calls(built) == 1 and first is not None
            stt.text = "delete the file no wait just open it"
            for i in range(0, 24000, 960):
                await ws.send(HEADER.pack(2, 0, 200 + i) + voiced(500)[i : i + 960])
            await asyncio.sleep(0.1)
            assert s.ahead is None and first._task.done() and not first.used
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title=stt.text)
            assert not first.used

    asyncio.run(run())


def test_a_stop_throws_the_early_plan_away(monkeypatch):
    built = setup(monkeypatch, CountingSTT(text="delete the file"), first_token_s=30)

    async def run():
        async with client() as (ws, s):
            await speak(ws, s, voiced(600), quiet(400))
            ahead = s.ahead
            assert ahead is not None
            await s.stop()
            await asyncio.sleep(0.05)
            assert s.ahead is None and ahead._task.done() and not s.tasks.list()

    asyncio.run(run())
    assert calls(built) == 1


@pytest.mark.parametrize("text", ["stop", "scroll down"])
def test_words_that_need_no_model_are_not_planned_early(monkeypatch, text):
    built = setup(monkeypatch, CountingSTT(text=text))

    async def run():
        async with client() as (ws, s):
            await speak(ws, s, voiced(600), quiet(400))
            assert s.ahead is None

    asyncio.run(run())
    assert calls(built) == 0


def test_a_failed_early_plan_is_asked_again(monkeypatch):
    built = setup(monkeypatch, CountingSTT(text="click the blue thing"))

    async def run():
        async with client() as (ws, s):
            await speak(ws, s, voiced(600), quiet(400))
            s.ahead._error = RuntimeError("HTTP 500")
            await send(ws, "input.audio.end")
            assert (await until(ws, "computer.commands"))["cmds"][0]["line"] == "click 4 6"
            assert calls(built) == 2

    asyncio.run(run())
