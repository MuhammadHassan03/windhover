"""Planning ahead: ask the model for the first turn while the user still holds
the talk keys (`plan_early` in the config, off by default).

Early transcription (audio/early.py) already transcribes a request in the
pause before the keys are released. With `plan_early`, that transcript also
starts the planner's request. Only its text is collected here: no line is
parsed, checked or run, and no task exists yet.

On release, the task starts as always. Its first planner request is built
from scratch, and the collected reply is used only when that request is the
same one: same words, same model, same screen (the exact JPEG), same elements,
same everything but the capture time. Then the model would be asked the very
same question, and its answer goes through the same parser, safety gate and
confirmations. Anything else (the user went on talking, the screen changed, a
stop) throws the reply away and asks again.

The price: the model can be called twice for one request, and the screen and
the words so far go to the chosen model before the keys are released.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re

from ..tasks import TaskStore

_CAPTURED = re.compile(r", captured at t=[0-9.]+s$", re.M)


class _Composed(Exception):
    """The first request is known; the brain that built it goes no further."""


class _Recorder:
    """Stands in for the model while a brain builds its first request."""

    supports_images = True
    supports_audio_in = False

    def __init__(self, name: str):
        self.name = name
        self.request = None

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.request = (messages, list(images), max_tokens)
        raise _Composed
        yield  # an async generator, like every provider


def _same(a, b) -> bool:
    """Whether two planner requests ask the same question."""

    def plain(request):
        messages, images, max_tokens = request
        return (
            [(m.role, _CAPTURED.sub("", m.content) if isinstance(m.content, str) else m.content) for m in messages],
            [f.jpeg for f in images],
            max_tokens,
        )

    return plain(a) == plain(b)


class PlanAhead:
    """One early planner request: its text so far, and what it was asked."""

    def __init__(self, text: str, spec: str, mode: str, task_id: int | None):
        self.text, self.spec, self.mode, self.task_id = text, spec, mode, task_id
        self.provider = None
        self.request = None
        self.used = False
        self._chunks: list[str] = []
        self._more = asyncio.Event()
        self._error: Exception | None = None
        self._ended = False
        self._task: asyncio.Task | None = None

    def fits(self, text: str, spec: str, mode: str) -> bool:
        return (self.text, self.spec, self.mode) == (text, spec, mode)

    async def compose(self, brain, tasks: TaskStore) -> bool:
        """Have `brain` (made for this only) build its first request, on a copy
        of the task list that already holds the task."""
        shadow = TaskStore()
        try:
            tasks.db.backup(shadow.db)
            shadow.next_id = lambda: self.task_id
            shadow.add(self.text, activate=True)
            self.provider, brain.provider = brain.provider, _Recorder(brain.provider.name)
            brain.tasks, brain.telemetry, brain.task = shadow, None, self.text
            try:
                await brain._turn(1)
            except _Composed:
                pass
            self.request = brain.provider.request
        finally:
            shadow.close()
        return self.request is not None

    def begin(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._collect())

    async def _collect(self) -> None:
        messages, images, max_tokens = self.request
        try:
            async for chunk in self.provider.stream(messages, images=images, max_tokens=max_tokens):
                self._chunks.append(chunk)
                self._more.set()
        except Exception as exc:
            self._error = exc
        finally:
            self._ended = True
            self._more.set()

    def answers(self, request) -> bool:
        """Whether the collected reply answers `request`. A failed one does not."""
        return self._task is not None and self._error is None and _same(self.request, request)

    async def reply(self):
        sent = 0
        try:
            while True:
                self._more.clear()
                while sent < len(self._chunks):
                    sent += 1
                    yield self._chunks[sent - 1]
                if self._ended:
                    break
                await self._more.wait()
            if self._error is not None:
                raise self._error
        finally:
            self.cancel()

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()


class AheadProvider:
    """The task's own provider, except that its first request may be answered
    by the reply collected while the user was still talking."""

    def __init__(self, provider, ahead: PlanAhead):
        self._provider = provider
        self._ahead: PlanAhead | None = ahead
        self._replied: PlanAhead | None = None

    def __getattr__(self, name):
        return getattr(self._provider, name)

    @property
    def timing(self):
        if self._replied is None:
            return getattr(self._provider, "timing", None)
        # Its headers came before this turn's request: no transport to report.
        timing = getattr(self._replied.provider, "timing", None)
        return dataclasses.replace(timing, headers_at=None) if timing is not None else None

    def stream(self, messages, *, images=(), max_tokens=800, **kwargs):
        ahead, self._ahead, self._replied = self._ahead, None, None
        if ahead is not None:
            if not kwargs and ahead.answers((messages, list(images), max_tokens)):
                ahead.used, self._replied = True, ahead
                return ahead.reply()
            ahead.cancel()
        return self._provider.stream(messages, images=images, max_tokens=max_tokens, **kwargs)
