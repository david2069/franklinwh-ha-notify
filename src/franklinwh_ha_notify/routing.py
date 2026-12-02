"""Presence- and Do-Not-Disturb-aware routing, with gradual escalation (#13).

Off until a bridge configures it: a :class:`Notifier` without a :class:`Router`, or a send
without a ``priority``, goes to exactly the targets given, as before.

The bridge supplies the pairings (the package holds no device list of its own):

- **people**: ``person.*`` entities, for "is anyone home";
- **phones**: a phone's notify target with its Companion DND sensor (iOS
  ``binary_sensor.<phone>_focus``, Android ``sensor.<phone>_do_not_disturb_sensor``) and
  its owner's ``person.*``;
- **rooms**: a room's occupancy, motion or mmWave ``binary_sensor``s with that room's
  speaker or tablet targets.

Routing by priority, P0 (most urgent) to P4:

===========  =====================================  =============================================
Priority     Phone                                  Speakers / tablets
===========  =====================================  =============================================
P0-P1        always, even through DND/Focus         occupied rooms; every room if unacknowledged
P2           skipped if DND/Focus on                only an occupied room, only if someone is home
P3-P4        skipped if DND/Focus on, or away       never
===========  =====================================  =============================================

Routing filters the targets the caller gives; a target in no pairing is sent as before.
Escalation (opt in per ask) adds the paired rooms: after ``after_s`` with no answer, the
occupied rooms; after another ``after_s``, every room (P0-P1 only). It stops on any
answer, on expiry, or when the notifier closes.

A state that is unknown, unavailable or can't be read never suppresses P0-P1: the phone
is sent anyway and a room whose occupancy is unknown is announced. Below P1 an unknown
DND or away state doesn't skip a phone either; a room is announced at P2 only when it is
known to be occupied and someone is known to be home (or no people are paired).

Every decision is recorded in the ledger as a ROUTED row: one entry per target, sent or
skipped, with the reason.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import quote

from .ha import HAInstance
from .targets import Target

P0, P1, P2, P3, P4 = 0, 1, 2, 3, 4

#: What HA reports for an entity it can't read; a missing entity reads as None.
UNKNOWN_STATES = frozenset({"unknown", "unavailable", "none", ""})

States = dict[tuple[str, str], str | None]      # (instance id, entity id) -> state


@dataclass(frozen=True)
class Phone:
    target: Target
    dnd: str | None = None          # binary_sensor.<phone>_focus / sensor.<phone>_do_not_disturb_sensor
    person: str | None = None       # person.* of the phone's owner, for "away"


@dataclass(frozen=True)
class Room:
    name: str
    sensors: tuple[str, ...] = ()   # occupancy / motion / mmWave binary_sensors
    targets: tuple[Target, ...] = ()  # the room's speaker or tablet targets


@dataclass(frozen=True)
class Pairings:
    """What the bridge pairs. Each phone's and room's entities are read from the HA
    instance of its own target(s); ``people`` from ``instance_id``, or when that is None,
    the instance of the first paired target."""
    people: tuple[str, ...] = ()
    phones: tuple[Phone, ...] = ()
    rooms: tuple[Room, ...] = ()
    instance_id: str | None = None

    def people_instance(self) -> str | None:
        if self.instance_id:
            return self.instance_id
        for t in [p.target for p in self.phones] + [t for r in self.rooms for t in r.targets]:
            return t.instance_id
        return None

    def entities(self) -> set[tuple[str, str]]:
        """Every (instance id, entity id) the routing reads."""
        out: set[tuple[str, str]] = set()
        pi = self.people_instance()
        if pi:
            out |= {(pi, e) for e in self.people}
        for p in self.phones:
            out |= {(p.target.instance_id, e) for e in (p.dnd, p.person) if e}
        for r in self.rooms:
            for iid in {t.instance_id for t in r.targets}:
                out |= {(iid, e) for e in r.sensors}
        return out


@dataclass(frozen=True)
class Escalation:
    """Opt in per ask: phone, then (no answer in ``after_s``) occupied rooms, then (another
    ``after_s``) every room."""
    after_s: float


@dataclass(frozen=True)
class Decision:
    target: str             # Target.key
    sent: bool
    reason: str


@dataclass
class Routed:
    priority: int
    targets: list[Target] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)

    def _add(self, t: Target, sent: bool, reason: str) -> None:
        self.decisions.append(Decision(t.key, sent, reason))
        if sent:
            self.targets.append(t)

    @property
    def summary(self) -> str:
        sent = sum(d.sent for d in self.decisions)
        return f"P{self.priority}: {sent} sent, {len(self.decisions) - sent} skipped"


def _known(v: str | None) -> str | None:
    return None if v is None or str(v).lower() in UNKNOWN_STATES else str(v)


def _dnd(v: str | None) -> bool | None:
    """iOS Focus is on/off; Android's DND sensor is off or a mode (priority_only,
    total_silence, alarms_only). None: unknown."""
    v = _known(v)
    return None if v is None else v.lower() != "off"


def _home(v: str | None) -> bool | None:
    """A person is home, away (not_home or any other zone), or None: unknown."""
    v = _known(v)
    return None if v is None else v.lower() == "home"


def _occupied(room: Room, iid: str, states: States) -> bool | None:
    vals = [_known(states.get((iid, e))) for e in room.sensors]
    if any(v is not None and v.lower() == "on" for v in vals):
        return True
    if vals and all(v is not None for v in vals):
        return False
    return None


def _anyone_home(p: Pairings, states: States) -> bool | None:
    """True / False / None (unknown); True when no people are paired (occupancy decides)."""
    people = list(p.people) + [ph.person for ph in p.phones if ph.person and ph.person not in p.people]
    if not people:
        return True
    pi = p.people_instance()
    homes = [_home(states.get((pi, e))) for e in p.people] + \
            [_home(states.get((ph.target.instance_id, ph.person)))
             for ph in p.phones if ph.person and ph.person not in p.people]
    if any(h is True for h in homes):
        return True
    return False if all(h is False for h in homes) else None


def _check(priority: int) -> None:
    if priority not in (P0, P1, P2, P3, P4):
        raise ValueError(f"priority is P0-P4 (0-4), not {priority!r}")


def _room_rule(priority: int, room: Room, occupied: bool | None, home: bool | None,
               every_room: bool = False) -> tuple[bool, str]:
    where = f"room {room.name}"
    if priority >= P3:
        return False, f"{where}: P{priority} is never announced"
    if priority <= P1:
        if occupied is True:
            return True, f"{where} occupied: announced"
        if occupied is None:
            return True, f"{where} occupancy unknown: announced (P{priority} is never suppressed)"
        if every_room:
            return True, f"{where} empty: announced in every room (unacknowledged)"
        return False, f"{where} empty: skipped (every room only if unacknowledged)"
    if home is False:
        return False, f"{where}: nobody home: skipped"
    if home is None:
        return False, f"{where}: nobody known to be home (person state unknown): skipped"
    if occupied is True:
        return True, f"{where} occupied, someone home: announced"
    if occupied is None:
        return False, f"{where} occupancy unknown: skipped (P2 needs an occupied room)"
    return False, f"{where} empty: skipped"


def _phone_rule(priority: int, ph: Phone, states: States) -> tuple[bool, str]:
    iid = ph.target.instance_id
    dnd = _dnd(states.get((iid, ph.dnd))) if ph.dnd else None
    home = _home(states.get((iid, ph.person))) if ph.person else None
    dnd_txt = {True: "Do Not Disturb on", False: "Do Not Disturb off",
               None: "Do Not Disturb unknown"}[dnd] if ph.dnd else "no Do Not Disturb sensor"
    if priority <= P1:
        return True, f"phone: {dnd_txt}: sent (P{priority} goes through)"
    if dnd is True:
        return False, f"phone: {dnd_txt}: skipped"
    if priority >= P3 and home is False:
        return False, f"phone: owner away: skipped (P{priority})"
    return True, f"phone: {dnd_txt}: sent"


def route(priority: int, targets: Iterable[Target], pairings: Pairings, states: States) -> Routed:
    """Which of ``targets`` a send at ``priority`` goes to, and why, from ``states`` as
    :func:`read_states` returns them. Pure: no I/O."""
    _check(priority)
    phones = {p.target.key: p for p in pairings.phones}
    rooms: dict[str, list[Room]] = {}
    for r in pairings.rooms:
        for t in r.targets:
            rooms.setdefault(t.key, []).append(r)
    home = _anyone_home(pairings, states)
    out = Routed(priority)
    for t in targets:
        if t.key in phones:
            out._add(t, *_phone_rule(priority, phones[t.key], states))
        elif t.key in rooms:
            rules = [_room_rule(priority, r, _occupied(r, t.instance_id, states), home)
                     for r in rooms[t.key]]
            out._add(t, *next((x for x in rules if x[0]), rules[0]))
        else:
            out._add(t, True, "not paired: sent as before")
    return out


def escalation_steps(priority: int) -> int:
    """How many escalation steps a priority has: P0-P1 two (occupied rooms, then every
    room), P2 one (occupied rooms), P3-P4 none (never announced)."""
    _check(priority)
    return 2 if priority <= P1 else 1 if priority == P2 else 0


def escalation_step(step: int, priority: int, pairings: Pairings, states: States,
                    already: set[str]) -> Routed:
    """Step 1: the paired rooms by the table (occupied ones). Step 2: every room. Targets
    in ``already`` (sent before) are left out."""
    _check(priority)
    home = _anyone_home(pairings, states)
    out = Routed(priority)
    seen = set(already)
    for r in pairings.rooms:
        for t in r.targets:
            if t.key in seen:
                continue
            seen.add(t.key)
            out._add(t, *_room_rule(priority, r, _occupied(r, t.instance_id, states), home,
                                    every_room=step >= 2))
    return out


async def _state(c, eid: str) -> str | None:
    try:
        r = await c.get(f"/api/states/{quote(eid)}")
        if r.status_code != 200:
            return None
        return r.json().get("state")
    except Exception:  # noqa: BLE001 — a state we can't read is unknown, never fatal
        return None


async def _instance_states(ha: HAInstance | None, iid: str, eids: list[str]) -> States:
    if ha is None:
        return {(iid, e): None for e in eids}
    try:
        async with ha.client() as c:
            vals = await asyncio.gather(*(_state(c, e) for e in eids))
    except Exception:  # noqa: BLE001
        vals = [None] * len(eids)
    return {(iid, e): v for e, v in zip(eids, vals)}


async def read_states(instances: dict[str, HAInstance], pairings: Pairings) -> States:
    """Every paired entity's state, from HA's REST API (``GET /api/states/<entity>``).
    An entity HA doesn't have, an error or a missing instance reads as None (unknown)."""
    by: dict[str, list[str]] = {}
    for iid, eid in sorted(pairings.entities()):
        by.setdefault(iid, []).append(eid)
    parts = await asyncio.gather(*(_instance_states(instances.get(iid), iid, eids)
                                   for iid, eids in by.items()))
    out: States = {}
    for p in parts:
        out.update(p)
    return out


@dataclass
class Router:
    """The bridge's pairings, given to ``Notifier(..., routing=Router(pairings))``.
    ``pairings`` may be replaced at any time (the next send uses the new ones). ``sleep``
    is for tests."""
    pairings: Pairings
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
