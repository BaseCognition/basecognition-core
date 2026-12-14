"""The SDK that runs inside the customer's process.

It records each tool call, reads the source system with the customer's own read functions
right after the write, rechecks while the record is missing, and sends everything to
BaseCognition. Decisions are made in BaseCognition; the SDK only decides locally when asked
to verify before the tool returns.
"""

import asyncio
import functools
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from basecognition.checks import Action, Read, Status, Verdict, evaluate
from basecognition.receipts import digest
from basecognition.rules import Rule, load_rules
from basecognition.sender import Sender

__version__ = "0.2.0"
log = logging.getLogger("basecognition")

ReadFn = Callable[[dict[str, Any], Any], Any]
SearchFn = Callable[..., Any]

_verifiers: dict[str, ReadFn] = {}
_searches: dict[str, SearchFn] = {}
_session: ContextVar[str | None] = ContextVar("bc_session", default=None)
_tenant: ContextVar[str | None] = ContextVar("bc_tenant", default=None)
_client: "Client | None" = None


def verifier(tool: str) -> Callable[[ReadFn], ReadFn]:
    """Register the read that checks `tool`. It gets (args, result) and returns the record
    as a dict (with a `property_id` key for the tenant check) or None when nothing is found.
    It must call the source system's API, never the customer's own database."""

    def register(fn: ReadFn) -> ReadFn:
        _verifiers[tool] = fn
        return fn

    return register


def search(name: str) -> Callable[[SearchFn], SearchFn]:
    """Register a search used to check promises that had no tool call."""

    def register(fn: SearchFn) -> SearchFn:
        _searches[name] = fn
        return fn

    return register


@contextmanager
def context(*, session_id: str, tenant: str | None = None) -> Iterator[None]:
    """Tie the tool calls inside this block to a conversation and a tenant."""
    s, t = _session.set(session_id), _tenant.set(tenant)
    try:
        yield
    finally:
        _session.reset(s)
        _tenant.reset(t)


class Client:
    def __init__(
        self,
        api_key: str,
        endpoint: str,
        agent: str,
        *,
        rules: list[dict[str, Any]] | None = None,
        spool: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        time_scale: float = 1.0,
    ) -> None:
        self.agent = agent
        self.sender = Sender(api_key, endpoint, spool=spool, transport=transport)
        self.rules: dict[str, Rule] = load_rules(rules or [])
        self._fetch_rules = rules is None
        self._rules_version = 0
        self._time_scale = time_scale
        self._tasks: set[asyncio.Future[Any]] = set()
        self._events: set[asyncio.Future[Any]] = set()
        self._started = False

    def spawn(self, coro: Awaitable[Any]) -> "asyncio.Future[Any]":
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: "asyncio.Future[Any]") -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("basecognition: background task failed", exc_info=task.exception())

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.spawn(
            self.sender.post(
                "/v1/register",
                {
                    "agent": self.agent,
                    "sdk_version": __version__,
                    "verifiers": sorted(_verifiers),
                    "searches": sorted(_searches),
                },
            )
        )
        if self._fetch_rules:
            self.spawn(self._refresh_rules())

    async def _refresh_rules(self) -> None:
        while True:
            query = urlencode({"since": self._rules_version, "agent": self.agent})
            response = await self.sender.get(f"/v1/rules?{query}")
            if response is not None and response.status_code == 200:
                body = response.json()
                self.rules = load_rules(body["rules"])
                self._rules_version = body["version"]
            await asyncio.sleep(300 * self._time_scale)

    async def read(self, tool: str, args: dict[str, Any], result: Any) -> Read:
        fn = _verifiers[tool]
        try:
            if inspect.iscoroutinefunction(fn):
                value = await fn(args, result)
            else:
                value = await asyncio.to_thread(fn, args, result)
        except Exception as exc:
            return Read(error=type(exc).__name__)
        if value is None:
            return Read(record=None)
        record = dict(value)
        return Read(record=record, property_id=record.pop("property_id", None))

    async def send_read(self, action_id: str, attempt: int, final: bool, read: Read) -> None:
        await self.sender.post(
            "/v1/records",
            {
                "action_id": action_id,
                "attempt": attempt,
                "final": final,
                "read_at": datetime.now(UTC).isoformat(),
                **read.model_dump(),
            },
        )

    def settled(self, action: Action, read: Read) -> Verdict | None:
        """Local view used to stop rechecks early and to verify before returning."""
        rule = self.rules.get(action.tool)
        if rule is None:
            return None
        return evaluate(rule, action, read, final=False)

    async def recheck(self, action_id: str, action: Action, start: int) -> None:
        rule = self.rules.get(action.tool)
        delays = [0, *(rule.rechecks if rule else [60, 300, 600])]
        waited = 0.0
        for attempt in range(start, len(delays)):
            await asyncio.sleep(max(0.0, delays[attempt] * self._time_scale - waited))
            waited = delays[attempt] * self._time_scale
            read = await self.read(action.tool, action.args, action.result)
            final = attempt == len(delays) - 1
            await self.send_read(action_id, attempt, final, read)
            verdict = self.settled(action, read)
            done = verdict.status == Status.CONFIRMED if verdict else read.record is not None
            if done or read.error:
                return

    async def run_searches(self, session_id: str) -> None:
        response = await self.sender.get(f"/v1/sessions/{session_id}/searches?wait=30", timeout=40)
        if response is None or response.status_code != 200:
            return
        for request in response.json()["searches"]:
            fn = _searches.get(request["name"])
            matches: list[dict[str, Any]] | None = None
            error = None
            if fn is None:
                error = "search_not_registered"
            else:
                try:
                    value = fn(**request["fields"])
                    matches = list(await value if inspect.isawaitable(value) else value)
                except Exception as exc:
                    error = type(exc).__name__
            await self.sender.post(
                f"/v1/searches/{request['id']}/result", {"matches": matches, "error": error}
            )

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.sender.close()


def init(
    api_key: str,
    *,
    endpoint: str = "https://api.basecognition.com",
    agent: str,
    rules: list[dict[str, Any]] | None = None,
    spool: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    time_scale: float = 1.0,
) -> Client:
    """Start the SDK. `rules` is for tests; normally rules are fetched from BaseCognition."""
    global _client
    _client = Client(
        api_key,
        endpoint,
        agent,
        rules=rules,
        spool=spool,
        transport=transport,
        time_scale=time_scale,
    )
    return _client


async def shutdown(wait: float = 0) -> None:
    """Wait up to `wait` seconds for background work, then stop."""
    global _client
    if _client is None:
        return
    if wait and _client._tasks:
        await asyncio.wait(_client._tasks, timeout=wait)
    await _client.close()
    _client = None


async def observe(
    tool: str,
    args: dict[str, Any],
    result: Any,
    *,
    error: str | None = None,
    verify: bool = False,
    timeout: float = 2.0,
) -> Verdict | None:
    """Record one tool call and start checking it.

    With `verify=True` the first read runs before this returns, and the local verdict comes
    back (confirmed, pending or unverifiable) so the agent only says "done" when it's true.
    """
    client = _client
    if client is None:
        return None
    client.start()
    session_id, tenant = _session.get(), _tenant.get()
    action = Action(tool=tool, args=args, result=result, error=error)
    action_id = digest({"tool": tool, "args": args, "session": session_id})[:24]
    sent = client.spawn(
        client.sender.post(
            "/v1/events",
            {
                "action_id": action_id,
                "session_id": session_id,
                "tenant": tenant,
                "agent": client.agent,
                "at": datetime.now(UTC).isoformat(),
                **action.model_dump(),
            },
        )
    )
    client._events.add(sent)
    sent.add_done_callback(client._events.discard)
    if error is not None or tool not in _verifiers:
        return None
    if not verify:
        client.spawn(_after(sent, client.recheck(action_id, action, start=0)))
        return None

    try:
        read = await asyncio.wait_for(client.read(tool, args, result), timeout)
    except TimeoutError:
        client.spawn(_after(sent, client.recheck(action_id, action, start=0)))
        return Verdict(status=Status.PENDING, reasons=["read_timeout"])
    client.spawn(_after(sent, client.send_read(action_id, 0, False, read)))
    verdict = client.settled(action, read) or Verdict(
        status=Status.PENDING if read.record is None else Status.UNVERIFIABLE,
        reasons=["no_rule"],
    )
    if verdict.status != Status.CONFIRMED and not read.error:
        client.spawn(_after(sent, client.recheck(action_id, action, start=1)))
    return verdict


async def _after(first: "asyncio.Future[Any]", then: Awaitable[Any]) -> None:
    """Send reads only after their event, so BaseCognition never sees a read for an unknown
    action."""
    await asyncio.gather(first, return_exceptions=True)
    await then


def action(
    tool: str, *, verify: bool = False, timeout: float = 2.0
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Decorate an async tool. With `verify=True`, a dict result gains `verified`:
    True when the record already shows it, otherwise "pending"."""

    def wrap(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        async def run(*args: Any, **kwargs: Any) -> Any:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            call_args = dict(bound.arguments)
            try:
                result = await fn(*args, **kwargs)
            except Exception as exc:
                await observe(tool, call_args, None, error=type(exc).__name__)
                raise
            verdict = await observe(tool, call_args, result, verify=verify, timeout=timeout)
            if verify and isinstance(result, dict):
                confirmed = verdict is not None and verdict.status == Status.CONFIRMED
                return {**result, "verified": True if confirmed else "pending"}
            return result

        return run

    return wrap


def transcript(session_id: str, turns: list[dict[str, Any]], *, tenant: str | None = None) -> None:
    """Send the conversation when it ends. Searches for promises run in the background."""
    client = _client
    if client is None:
        return
    client.start()

    pending_events = list(client._events)

    async def send() -> None:
        await asyncio.gather(*pending_events, return_exceptions=True)
        await client.sender.post(
            "/v1/transcripts",
            {
                "session_id": session_id,
                "tenant": tenant,
                "agent": client.agent,
                "turns": turns,
            },
        )
        await client.run_searches(session_id)

    client.spawn(send())


def session_end(session_id: str) -> None:
    """Mark a chat session as ended, for channels without a natural end."""
    client = _client
    if client is None:
        return
    client.spawn(client.sender.post(f"/v1/sessions/{session_id}/end", {}))
