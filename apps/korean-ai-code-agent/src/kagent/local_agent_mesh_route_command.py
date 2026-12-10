"""#9422: the decision core behind ``PADIEM_MESH_ROUTE_COMMAND``.

When route delivery is switched on (it is off by default) the standby supervisor
runs the approved route executable once per pass and treats exit status 0 as
"the route is applied". This module is that executable's judgement. It reads one
JSON request on standard input::

    {"route_target": "com2" | "oracle", "epoch": <int >= 1>, "route_generation": <int >= 0>}

and exits 0 only after a provider applied that route and a fresh observation
shows it as the single active route. Every other outcome exits non-zero, which
the supervisor reads as "not applied": the claim gates stay closed.

Why a generation and not the epoch alone. In the ordered handoff the claim epoch
moves only after the device has reconnected, so one epoch can carry a route
intent to the standby, back to the primary and to the standby again. The epoch
cannot tell such a new intent from a late replay of an old one. The supervisor's
route generation grows by one on every route move and never goes back, and the
ledger keeps the last generation this host acted on:

* a lower generation or a lower epoch is refused (late or replayed intent);
* the same generation naming another target or epoch is refused;
* the same request is observed again, and re-applied only when it is not active;
* a newer generation is written to the ledger as attempted BEFORE the provider
  is called, so a crash between applying and recording can never let an older
  generation through afterwards.

No provider ships here. Which transport moves the route (a connector swap on the
dedicated tunnel, a DNS record or a load balancer) is an owner decision, and each
provider arrives with its own contract tests. Without an approved provider the
command judges the request against the ledger, prints the verdict, changes
nothing and exits 3. Provider errors and responses never reach the output.
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Protocol, TextIO

from .contracts import ContractError
from .local_agent_mesh_connection_route import TARGET_COM2, TARGET_ORACLE

LEDGER_PATH = "PADIEM_MESH_ROUTE_LEDGER_PATH"
PROVIDER = "PADIEM_MESH_ROUTE_PROVIDER"
LEDGER_SCHEMA = "padiem_mesh_route_ledger/v1"
TARGETS = (TARGET_COM2, TARGET_ORACLE)
REQUEST_KEYS = frozenset({"route_target", "epoch", "route_generation"})

EXIT_APPLIED = 0
EXIT_INVALID = 2
EXIT_NO_PROVIDER = 3
EXIT_REFUSED = 4
EXIT_UNVERIFIED = 5

APPLY = "apply"
REVERIFY = "reverify"
REFUSE = "refuse"


@dataclass(frozen=True)
class RouteRequest:
    route_target: str
    epoch: int
    route_generation: int


@dataclass(frozen=True)
class LedgerEntry:
    route_target: str
    epoch: int
    route_generation: int
    applied: bool


@dataclass(frozen=True)
class Judgement:
    action: str
    reason: str


class RouteProvider(Protocol):
    """One transport that can move the single active MeshCentral route."""

    def active_targets(self) -> frozenset[str]:
        """Every target the transport currently routes agents to."""

    def apply(self, target: str) -> None:
        """Make ``target`` the single active route."""


#: Approved providers by name. Empty until the owner picks the transport.
PROVIDERS: dict[str, Callable[[Mapping[str, str]], RouteProvider]] = {}


def _count(value: object, *, least: int) -> bool:
    return type(value) is int and value >= least


def parse_request(text: str) -> RouteRequest:
    """Accept exactly the supervisor's request; anything else is refused."""
    try:
        raw = json.loads(text)
    except ValueError:
        raise ContractError("the route request is not JSON") from None
    if not isinstance(raw, dict) or set(raw) != REQUEST_KEYS:
        raise ContractError(
            "the route request must carry route_target, epoch and route_generation only")
    if raw["route_target"] not in TARGETS:
        raise ContractError("the route target is unknown")
    if not _count(raw["epoch"], least=1):
        raise ContractError("the epoch must be a positive integer")
    if not _count(raw["route_generation"], least=0):
        raise ContractError("the route generation must be a non-negative integer")
    return RouteRequest(raw["route_target"], raw["epoch"], raw["route_generation"])


def read_ledger(path: str) -> Optional[LedgerEntry]:
    """The last route intent this host acted on; a damaged ledger is never guessed."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError):
        raise ContractError("the route ledger is unreadable; it is left as it is") from None
    if (not isinstance(raw, dict) or raw.get("schema") != LEDGER_SCHEMA
            or raw.get("route_target") not in TARGETS
            or not _count(raw.get("epoch"), least=1)
            or not _count(raw.get("route_generation"), least=0)
            or raw.get("state") not in ("attempted", "applied")):
        raise ContractError("the route ledger is damaged; it is left as it is")
    return LedgerEntry(raw["route_target"], raw["epoch"], raw["route_generation"],
                       raw["state"] == "applied")


def write_ledger(path: str, request: RouteRequest, *, applied: bool,
                 clock: Callable[[], float] = time.time) -> None:
    payload = {
        "schema": LEDGER_SCHEMA,
        "route_target": request.route_target,
        "epoch": request.epoch,
        "route_generation": request.route_generation,
        "state": "applied" if applied else "attempted",
        "updated_at": clock(),
    }
    temporary = path + ".tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def judge(ledger: Optional[LedgerEntry], request: RouteRequest) -> Judgement:
    """Order route intents by generation; the epoch may only stay or rise."""
    if ledger is None:
        return Judgement(APPLY, "the first route intent on this host")
    if request.epoch < ledger.epoch:
        return Judgement(REFUSE, "the epoch went back")
    if request.route_generation < ledger.route_generation:
        return Judgement(REFUSE, "an older route intent arrived late")
    if request.route_generation == ledger.route_generation:
        if (request.route_target, request.epoch) == (ledger.route_target, ledger.epoch):
            return Judgement(REVERIFY, "the same route intent again")
        return Judgement(REFUSE, "one route intent named two different routes")
    return Judgement(APPLY, "a newer route intent")


@dataclass(frozen=True)
class Outcome:
    code: int
    result: str
    reason: str
    request: Optional[RouteRequest] = None

    def line(self) -> str:
        payload: dict[str, object] = {"result": self.result, "reason": self.reason}
        if self.request is not None:
            payload.update(route_target=self.request.route_target, epoch=self.request.epoch,
                           route_generation=self.request.route_generation)
        return json.dumps(payload, sort_keys=True)


def _observe(provider: RouteProvider) -> Optional[frozenset[str]]:
    # A provider error may carry an address or a credential in its message, so
    # only the fact that the observation failed is kept.
    try:
        seen = provider.active_targets()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(seen, (set, frozenset)) or not set(seen) <= set(TARGETS):
        return None
    return frozenset(seen)


def execute(request: RouteRequest, *, ledger_path: str,
            provider: Optional[RouteProvider],
            clock: Callable[[], float] = time.time) -> Outcome:
    """Judge, then apply and verify through the provider. Exit 0 only when proven."""
    ledger = read_ledger(ledger_path)
    verdict = judge(ledger, request)
    if verdict.action == REFUSE:
        return Outcome(EXIT_REFUSED, "refused", verdict.reason, request)
    if provider is None:
        return Outcome(EXIT_NO_PROVIDER, "not_applied",
                       f"no approved route provider; would {verdict.action}: {verdict.reason}",
                       request)
    before = _observe(provider)
    if before is None:
        return Outcome(EXIT_UNVERIFIED, "unverified",
                       "the provider could not report the active route", request)
    if len(before) > 1:  # tier-limit-keep: 2 두 경로가 함께 활성이면 양쪽에서 실행될 수 있다
        return Outcome(EXIT_UNVERIFIED, "refused",
                       "more than one route is active; nothing was changed", request)
    try:
        if verdict.action == REVERIFY and before == {request.route_target}:
            if ledger is not None and not ledger.applied:
                write_ledger(ledger_path, request, applied=True, clock=clock)
            return Outcome(EXIT_APPLIED, "applied", "the route is already active", request)
        if verdict.action == APPLY:
            write_ledger(ledger_path, request, applied=False, clock=clock)
    except OSError:
        return Outcome(EXIT_INVALID, "invalid",
                       "the route ledger could not be written; nothing was applied", request)
    try:
        provider.apply(request.route_target)
    except Exception:  # noqa: BLE001 - same reason as _observe
        return Outcome(EXIT_UNVERIFIED, "unverified",
                       "the provider did not apply the route", request)
    if _observe(provider) != frozenset({request.route_target}):
        return Outcome(EXIT_UNVERIFIED, "unverified",
                       "the route is not observed as the single active route", request)
    try:
        write_ledger(ledger_path, request, applied=True, clock=clock)
    except OSError:
        return Outcome(EXIT_UNVERIFIED, "unverified",
                       "the route is active but the ledger could not record it", request)
    return Outcome(EXIT_APPLIED, "applied", verdict.reason, request)


def main(
    environ: Optional[Mapping[str, str]] = None,
    *,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    providers: Optional[Mapping[str, Callable[[Mapping[str, str]], RouteProvider]]] = None,
) -> int:
    env = os.environ if environ is None else environ
    registry = PROVIDERS if providers is None else providers
    try:
        request = parse_request((sys.stdin if stdin is None else stdin).read())
        ledger_path = str(env.get(LEDGER_PATH, "")).strip()
        if not ledger_path or not os.path.isabs(ledger_path):
            raise ContractError("the route ledger needs an absolute path")
        name = str(env.get(PROVIDER, "")).strip()
        if name and name not in registry:
            raise ContractError("the route provider is not approved")
        provider: Optional[RouteProvider] = None
        if name:
            try:
                provider = registry[name](env)
            except Exception:  # noqa: BLE001 - same reason as _observe
                raise ContractError("the route provider could not start") from None
        outcome = execute(request, ledger_path=ledger_path, provider=provider)
    except ContractError as exc:
        outcome = Outcome(EXIT_INVALID, "invalid", str(exc))
    print(outcome.line(), file=sys.stdout if stdout is None else stdout)
    return outcome.code


__all__ = [
    "EXIT_APPLIED", "EXIT_INVALID", "EXIT_NO_PROVIDER", "EXIT_REFUSED", "EXIT_UNVERIFIED",
    "LEDGER_PATH", "PROVIDER", "PROVIDERS", "LedgerEntry", "Outcome", "RouteProvider",
    "RouteRequest", "execute", "judge", "main", "parse_request", "read_ledger", "write_ledger",
]


if __name__ == "__main__":
    raise SystemExit(main())
