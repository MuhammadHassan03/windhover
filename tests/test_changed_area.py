"""The brain's `changed` flag follows the area the client compared on raw
pixels: a blinking caret is not "the click worked", a check mark is."""

import asyncio
import json
from io import BytesIO

import pytest
from PIL import Image

from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.server.session import CARET_REPEAT_S, HEADER, Session
from freefall.types import Frame
from test_brain import make


class Client:
    """Sends frames as a client does: the JPEG, then its metadata."""

    def __init__(self):
        self.s = Session(Config(log_sessions=False))
        self.seq = 0
        self.t = 100.0
        self.s.clock.now = lambda: self.t

    def jpeg(self, size=(640, 400)):
        buf = BytesIO()
        Image.new("RGB", size, (self.seq % 256, 0, 0)).save(buf, "JPEG")
        return buf.getvalue()

    def pixels(self, dt=0.5, size=(640, 400), skip=0):
        self.seq += 1 + skip
        self.t += dt
        self.s.media(HEADER.pack(1, self.t, self.seq) + self.jpeg(size))
        return self.s.ring.newest()

    def meta(self, rect, **extra):
        data = {"seq": self.seq, "display": 1, "captured": self.t, "windows": 1, **extra}
        if rect is not None:
            data["changed_rect"] = rect
        asyncio.run(self.s.receive(json.dumps({"type": "media.frame.meta", "data": data})))

    def frame(self, rect, dt=0.5, size=(640, 400), skip=0, **extra):
        f = self.pixels(dt, size, skip)
        self.meta(rect, **extra)
        return f.changed


CARET = [120, 80, 2, 18]


@pytest.fixture
def client():
    c = Client()
    c.frame(None)
    yield c
    c.s.tasks.close()


def test_a_blinking_caret_is_a_change_once(client):
    assert client.frame(CARET), "it appeared: the click into the field worked"
    assert [client.frame(CARET) for _ in range(4)] == [False] * 4


def test_a_caret_somewhere_else_or_after_a_long_quiet_is_a_change(client):
    client.frame(CARET)
    assert client.frame([300, 80, 2, 18])
    assert client.frame(CARET, dt=CARET_REPEAT_S + 1)


@pytest.mark.parametrize("rect", [[50, 60, 13, 13], [50, 60, 7, 6], [50, 60, 4, 4], [50, 60, 200, 2]])
def test_a_small_control_that_changed_always_counts(client, rect):
    assert [client.frame(rect) for _ in range(3)] == [True] * 3


def test_an_empty_area_never_hides_pixels_that_differ(client):
    """The Mac app compares a coarse grid: it says [] for a small check mark.
    Believing it told the model its click had failed, and cost 1.3 s a click."""
    changes = client.s.ring.changes
    assert client.frame([])
    assert client.s.ring.changes == changes + 1 and client.s.ring.retracted_after(0) == 0


def test_the_same_picture_again_is_no_change(client):
    same = client.jpeg()
    client.jpeg = lambda size=(640, 400): same
    client.frame([])
    assert not client.frame([])


@pytest.mark.parametrize("how", [{"skip": 1}, {"windows": 2}, {"size": (640, 420)}, {"rect": None}])
def test_when_it_cannot_tell_the_frame_still_counts(client, how):
    assert client.frame(**{"rect": [], **how})


def _acted(brain, seq0, changes0):
    brain._seq_at_mutation, brain._changes_at_mutation = seq0, changes0


def test_a_frame_retracted_after_the_click_does_not_hide_the_next_change():
    """The frame was counted before the click and its metadata came after it."""
    brain, *_ = make(['done "x"\n'])
    ring = brain.ring
    early = ring.push(Frame(b"a", 10, 10, 1.0, changed=True))
    _acted(brain, ring.seq, ring.changes)
    ring.retract(early)
    assert not brain._moved_since_mutation(None)
    blink = ring.push(Frame(b"b", 10, 10, 2.0, changed=True))
    ring.retract(blink)
    assert not brain._moved_since_mutation(None)
    ring.push(Frame(b"c", 10, 10, 3.0, changed=True))
    assert brain._moved_since_mutation(None)


def _watch(rects, decider, gap=0.03):
    brain, *_ = make(['done "x"\n'], decider=decider)
    brain.task = "t"

    async def go():
        brain._last_dispatch_t = None
        asked_t = brain.clock.now()
        await asyncio.sleep(0.03)  # before Python 3.13 the Windows clock moves every 16 ms
        watch = asyncio.create_task(brain._replan_watch(asked_t))
        for rect in rects:
            f = Frame(b"x", 1000, 500, brain.clock.now(), changed=True)
            f.meta["changed_rect"] = rect
            brain.ring.push(f)
            await asyncio.sleep(gap)
        await asyncio.sleep(0.3)
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)

    asyncio.run(go())
    return len([c for c in decider.calls if "needs_replan" in c["questions"]])


def test_a_dialog_followed_at_once_by_a_small_change_is_still_asked_about():
    assert _watch([[200, 100, 500, 300], [5, 5, 2, 18]], FakeDecider({"needs_replan": 0.0})) == 1


def test_a_fast_client_does_not_ask_the_decider_more_often():
    """Thirty new areas in about a second: no more questions than a client
    sending one frame a second could cause in the same window."""
    rects = [[(i * 37) % 700, (i * 53) % 200, 300, 300] for i in range(30)]
    assert _watch(rects, FakeDecider({"needs_replan": 0.0})) <= 3
