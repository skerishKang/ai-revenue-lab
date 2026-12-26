"""How soon a connected helper is back after its server was away, and that nobody else got faster.

One helper runs against a stand-in server on a clock of its own: no waiting, no network, no PC.
"""
from __future__ import annotations

import json
import random
import threading

import pytest

from claw_connect import helper_door_client as door_client
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_direct_jobs import IDLE_TAKE, DirectHelper, JobsDoor
from claw_connect.helper_door_client import (
    DOOR_FAILURE_LIMIT, DOOR_FAILURE_WINDOW_SECONDS, FIRST_WAIT, SHORT_WAITS, DoorAnswer, HelperDoorClient,
)

KEY = DeviceKey(node="node//fixtureNodeAbcdef$@123456", seed=bytes(range(3, 35)))
START, HELD = 1_765_000_000.0, 20.0
MINUTE = 60


class World:
    """A server that is up, away for ``away`` seconds from ``gone_at``, and up again.

    ``how`` it goes: "cut" ends the held ask at once, "calm" ends it with an answer that has no
    word to ask again (a server told to stop), "hang" lets every request run into its timeout.
    ``back`` is what it answers once it is back; None is the usual answers.
    """

    def __init__(self, *, away=0.0, gone_at=100.0, how="cut", spread=lambda: 0.0, back=None, lasts=7200.0):
        self.now, self.how, self.back = START, how, back
        self.gone, self.up = START + gone_at, START + gone_at + away
        self.ends, self.stop = START + lasts, threading.Event()
        self.sent: list[tuple[str, float, str]] = []
        self.returned: float | None = None
        self.until_back = back is None
        self.door = HelperDoorClient(key=KEY, post=self._knock, clock=lambda: self.now, spread=spread,
                                     elapsed=lambda: self.now)
        self.helper = DirectHelper(
            door=self.door, secret=b"f" * 64, limit=2, execute=lambda request, sink: None,
            jobs=JobsDoor(door=self.door, key=KEY, take_post=self._take, report_post=self._take))

    def _said(self, kind, outcome):
        self.sent.append((kind, self.now, outcome))
        if self.now > self.ends or len(self.sent) > 5000:
            self.stop.set()

    def _away(self, timeout):
        if self.how == "hang":
            self.now += timeout
        raise OSError("not heard")

    def _answer(self, **body):
        return DoorAnswer(200, {}, json.dumps({"ok": True, "server_time": int(self.now), **body}).encode())

    def _knock(self, *_):
        if self.gone <= self.now < self.up:
            self._said("knock", "away")
            self._away(10)
        if self.now >= self.up and self.back is not None:
            self._said("knock", str(self.back.status))
            return self.back
        self._said("knock", "ok")
        return self._answer(connected=True, pc="123456")

    def _take(self, *_):
        if self.gone <= self.now < self.up:
            self._said("ask", "away")
            self._away(30)
        if self.now >= self.up:
            self._said("ask", "ok" if self.back is None else str(self.back.status))
            if self.back is not None:
                return self.back
            if self.returned is None:
                self.returned = self.now - self.up
                if self.until_back:
                    self.stop.set()
        else:
            self._said("ask", "ok")
            if self.now + HELD > self.gone:
                self.now = self.gone
                if self.how == "calm":
                    return self._answer(job=None)
                self._away(30)
        self.now += HELD
        return self._answer(job=None, ask_again=True)

    def run(self):
        def wait(seconds):
            assert seconds >= 0
            self.now += seconds
            return self.stop.is_set() or self.now > self.ends

        self.helper.run(self.stop, wait=wait)
        return self


def back_after(away, how, count=60):
    chance = random.Random(7)
    return [World(away=away, how=how, spread=chance.random, gone_at=100 + chance.random() * HELD).run().returned
            for _ in range(count)]


#: The longest a helper stays away after its server is back. Before the short tries: 120, 97, 87 seconds for a
#: cut of 1, 23 and 33 seconds, and up to 117 for a server that stopped calmly for 33.
@pytest.mark.parametrize("away, how, longest", [
    (1, "cut", 7), (23, "cut", 30), (33, "cut", 20),
    (1, "calm", 7), (23, "calm", 8), (33, "calm", 28),
    (1, "hang", 30), (23, "hang", 40), (33, "hang", 40),
])
def test_after_a_restart_the_helper_is_back_within_seconds(away, how, longest):
    assert max(back_after(away, how)) <= longest


@pytest.mark.parametrize("how", ["cut", "calm"])
@pytest.mark.parametrize("away", [60, 3 * MINUTE, 30 * MINUTE])
def test_a_long_outage_keeps_the_pauses_it_always_had(away, how):
    assert max(back_after(away, how)) <= door_client.LONGEST_WAIT + FIRST_WAIT
    tries = [moment - START - 110 for kind, moment, said in World(away=away, how=how, gone_at=110).run().sent if said == "away"]
    assert tries[:4] == ([0, 5, 15, 35] if how == "cut" else [5, 15, IDLE_TAKE, IDLE_TAKE + 20])
    usual = FIRST_WAIT if how == "cut" else IDLE_TAKE + FIRST_WAIT
    ladder = [usual, usual + 120, usual + 360, usual + 840, usual + 1440]
    assert tries[4:] == [moment for moment in ladder if moment < away]


def test_requests_that_hang_never_move_the_first_knock_past_its_old_moment():
    """Each short try may take its whole thirty seconds; the knock comes when the usual pause is over."""
    for spread in (0.0, 0.5, 0.999):
        world = World(away=30 * MINUTE, how="hang", gone_at=110, spread=lambda: spread).run()
        first = next(moment for kind, moment, _ in world.sent if kind == "knock" and moment > START + 1)
        lost_at = START + 110 + 30
        # Before the short tries: the knock right after the loss took its ten seconds, then the pause.
        assert first - lost_at <= 30 + FIRST_WAIT * (1 + spread)


def test_a_connection_lost_while_the_server_is_there_is_made_again_at_once():
    """The PC slept or its network changed: the held ask is gone, the next one is answered."""
    world = World(away=0, how="cut").run()
    assert world.returned == 0


def test_a_network_that_needs_some_seconds_after_the_pc_woke_is_waited_for_in_short_steps():
    assert max(back_after(4, "cut")) <= 4
    assert max(back_after(12, "cut")) <= 11


def test_every_outage_gets_its_own_short_tries_but_only_after_a_real_answer():
    door = HelperDoorClient(key=KEY, post=None, spread=lambda: 0.0, elapsed=lambda: 0.0)
    pauses = [door.lost() for _ in range(5)]
    assert pauses == [(0, True), (5, True), (10, True), (20, True), (60, False)]
    door.heard()
    assert door.lost() == (0, True) and door.lost() == (5, True)


# -- the server's limits --------------------------------------------------------------------------------
def refused_in_any_window(world):
    moments = [moment for _, moment, said in world.sent if said == "404"]
    return max(sum(start <= moment < start + DOOR_FAILURE_WINDOW_SECONDS for moment in moments) for start in moments)


def test_a_refused_key_gets_no_short_try_and_stays_under_the_failure_limit():
    refused = DoorAnswer(404, {}, b"{}")
    for away, how in ((0, "cut"), (23, "cut"), (33, "calm")):
        world = World(away=away, how=how, gone_at=110, back=refused, lasts=3 * 3600).run()
        moments = [moment for _, moment, said in world.sent if said == "404"]
        gaps = [later - earlier for earlier, later in zip(moments, moments[1:])]
        # The ask is refused, the knock right after it too, and from there the door's own ladder.
        assert gaps[:6] == [0, 60, 120, 240, 480, 600]
        assert refused_in_any_window(world) <= 5 < DOOR_FAILURE_LIMIT


def test_told_that_it_asks_too_often_the_helper_waits_as_it_was_told():
    world = World(away=0, back=DoorAnswer(429, {"retry-after": "37"}, b"{}"), lasts=1000).run()
    moments = [moment for kind, moment, said in world.sent if said == "429"]
    assert len(moments) > 5 and {later - earlier for earlier, later in zip(moments, moments[1:])} == {37}


def test_a_server_that_keeps_coming_and_going_never_sees_more_than_its_minute_allows():
    """Answers and silence in turn, the worst case for the short tries: six knocks and sixty asks a minute."""
    asks, knocks, now = [], [], [START]
    stop = threading.Event()

    def knock(*_):
        knocks.append(now[0])
        return DoorAnswer(200, {}, json.dumps({"ok": True, "connected": True, "pc": "123456",
                                               "server_time": int(now[0])}).encode())

    def take(*_):
        asks.append(now[0])
        if len(asks) % 6 == 0:
            now[0] += HELD
            return DoorAnswer(200, {}, json.dumps({"ok": True, "server_time": int(now[0]), "job": None,
                                                   "ask_again": True}).encode())
        raise OSError("not heard")

    door = HelperDoorClient(key=KEY, post=knock, clock=lambda: now[0], spread=lambda: 0.0, elapsed=lambda: now[0])
    helper = DirectHelper(door=door, jobs=JobsDoor(door=door, key=KEY, take_post=take, report_post=take),
                          secret=b"f" * 64, limit=2, execute=lambda request, sink: None)

    def wait(seconds):
        now[0] += seconds
        return now[0] > START + 3600

    helper.run(stop, wait=wait)

    def most(moments):
        return max(sum(start <= moment < start + MINUTE for moment in moments) for start in moments)

    assert most(asks) <= 12 and most(knocks) <= 2


def test_many_pcs_that_lost_the_server_together_do_not_come_back_in_one_moment():
    chance = random.Random(11)
    pcs, arrivals = 200, []
    for _ in range(pcs):
        world = World(away=23, how="cut", spread=chance.random).run()
        arrivals.append(world.returned)
    spread_out = max(arrivals) - min(arrivals)
    assert spread_out >= SHORT_WAITS[-1] / 2
    busiest = max(sum(start <= moment < start + 1 for moment in arrivals) for start in arrivals)
    assert busiest <= pcs / 5
