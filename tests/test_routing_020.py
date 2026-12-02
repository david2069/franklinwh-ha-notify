"""0.2.0: presence- and Do-Not-Disturb-aware routing, with gradual escalation (#13)."""
import asyncio
import pathlib

import pytest

from franklinwh_ha_notify import (NO, P0, P1, P2, P3, P4, YES, Button, Escalation, Event,
                                  Notifier, Pairings, Phone, Room, Router, Target, Templates,
                                  read_states, route)

from conftest import TOKEN

ALICE = Target("home", "mobile_app_alice", "Alice")
BOB = Target("home", "mobile_app_bob", "Bob")
KITCHEN_SPK = Target("home", "alexa_media_kitchen", "Kitchen")
LOUNGE_TAB = Target("home", "mobile_app_lounge_tablet", "Lounge tablet")
EMAIL = Target("home", "email_me", "Email")

ALICE_FOCUS = "binary_sensor.alice_iphone_focus"                 # iOS
BOB_DND = "sensor.bob_pixel_do_not_disturb_sensor"               # Android
PAIRS = Pairings(
    people=("person.alice", "person.bob"),
    phones=(Phone(ALICE, dnd=ALICE_FOCUS, person="person.alice"),
            Phone(BOB, dnd=BOB_DND, person="person.bob")),
    rooms=(Room("Kitchen", ("binary_sensor.kitchen_mmwave",), (KITCHEN_SPK,)),
           Room("Lounge", ("binary_sensor.lounge_motion", "binary_sensor.lounge_occupancy"),
                (LOUNGE_TAB,))))
ALL = [ALICE, BOB, KITCHEN_SPK, LOUNGE_TAB, EMAIL]

#: Everyone home, no DND, both rooms occupied.
CALM = {"person.alice": "home", "person.bob": "home", ALICE_FOCUS: "off", BOB_DND: "off",
        "binary_sensor.kitchen_mmwave": "on", "binary_sensor.lounge_motion": "on",
        "binary_sensor.lounge_occupancy": "off"}


def _st(**over):
    """States keyed (instance, entity) as read_states returns them."""
    s = dict(CALM)
    for k, v in over.items():
        s[k.replace("__", ".")] = v
    return {("home", k): v for k, v in s.items()}


def _sent(r):
    return {t.service for t in r.targets}


def _why(r, target):
    return next(d.reason for d in r.decisions if d.target == target.key)


# --- the routing table, row by row ----------------------------------------------------

@pytest.mark.parametrize("prio", [P0, P1])
def test_p0_p1_phones_always_even_through_dnd_and_away(prio):
    s = _st(binary_sensor__alice_iphone_focus="on", sensor__bob_pixel_do_not_disturb_sensor="priority_only",
            person__bob="not_home")
    r = route(prio, ALL, PAIRS, s)
    assert {"mobile_app_alice", "mobile_app_bob"} <= _sent(r)
    assert "Do Not Disturb on" in _why(r, ALICE) and "sent" in _why(r, ALICE)


@pytest.mark.parametrize("prio", [P0, P1])
def test_p0_p1_announce_in_occupied_rooms_not_empty_ones(prio):
    r = route(prio, ALL, PAIRS, _st(binary_sensor__kitchen_mmwave="off"))
    assert "mobile_app_lounge_tablet" in _sent(r)
    assert "alexa_media_kitchen" not in _sent(r)
    assert "empty" in _why(r, KITCHEN_SPK)


def test_p2_phone_skipped_when_dnd_on():
    r = route(P2, ALL, PAIRS, _st(binary_sensor__alice_iphone_focus="on"))
    assert "mobile_app_alice" not in _sent(r) and "mobile_app_bob" in _sent(r)
    assert "Do Not Disturb on" in _why(r, ALICE) and "skipped" in _why(r, ALICE)


def test_p2_android_dnd_modes_count_as_on():
    for mode in ("priority_only", "total_silence", "alarms_only"):
        r = route(P2, [BOB], PAIRS, _st(sensor__bob_pixel_do_not_disturb_sensor=mode))
        assert not r.targets, mode


def test_p2_announces_only_in_an_occupied_room_and_only_if_someone_is_home():
    r = route(P2, ALL, PAIRS, _st(binary_sensor__kitchen_mmwave="off"))
    assert "mobile_app_lounge_tablet" in _sent(r) and "alexa_media_kitchen" not in _sent(r)
    r = route(P2, ALL, PAIRS, _st(person__alice="not_home", person__bob="Work"))
    assert not ({"alexa_media_kitchen", "mobile_app_lounge_tablet"} & _sent(r))
    assert "nobody home" in _why(r, KITCHEN_SPK)


def test_p2_away_phone_still_gets_it():
    r = route(P2, [ALICE], PAIRS, _st(person__alice="not_home"))
    assert _sent(r) == {"mobile_app_alice"}


@pytest.mark.parametrize("prio", [P3, P4])
def test_p3_p4_phone_skipped_on_dnd_or_away(prio):
    r = route(prio, [ALICE, BOB], PAIRS, _st(binary_sensor__alice_iphone_focus="on",
                                            person__bob="not_home"))
    assert not r.targets
    assert "Do Not Disturb on" in _why(r, ALICE)
    assert "away" in _why(r, BOB)


@pytest.mark.parametrize("prio", [P3, P4])
def test_p3_p4_never_announced(prio):
    r = route(prio, ALL, PAIRS, _st())
    assert _sent(r) == {"mobile_app_alice", "mobile_app_bob", "email_me"}
    assert "never announced" in _why(r, KITCHEN_SPK)


def test_a_target_in_no_pairing_is_sent_as_today():
    for prio in (P0, P2, P4):
        r = route(prio, [EMAIL], PAIRS, _st(person__alice="not_home", person__bob="not_home"))
        assert _sent(r) == {"email_me"}
        assert "not paired" in _why(r, EMAIL)


def test_priority_out_of_range_is_an_error():
    with pytest.raises(ValueError):
        route(5, ALL, PAIRS, _st())


# --- unknown and unavailable never suppress P0-P1 ---------------------------------------

UNKNOWNS = ["unknown", "unavailable", None, ""]


@pytest.mark.parametrize("bad", UNKNOWNS)
@pytest.mark.parametrize("prio", [P0, P1])
def test_unknown_states_never_suppress_p0_p1(prio, bad):
    s = {("home", e): bad for e in CALM}
    r = route(prio, ALL, PAIRS, s)
    assert _sent(r) == {t.service for t in ALL}
    assert "unknown" in _why(r, KITCHEN_SPK)


@pytest.mark.parametrize("prio", [P0, P1])
def test_missing_states_never_suppress_p0_p1(prio):
    assert _sent(route(prio, ALL, PAIRS, {})) == {t.service for t in ALL}


@pytest.mark.parametrize("bad", UNKNOWNS)
def test_dnd_unknown_does_not_skip_a_phone_at_any_priority(bad):
    for prio in (P2, P3, P4):
        r = route(prio, [ALICE], PAIRS, _st(binary_sensor__alice_iphone_focus=bad))
        assert _sent(r) == {"mobile_app_alice"}
        assert "Do Not Disturb unknown" in _why(r, ALICE)


def test_dnd_off_sends_at_every_priority():
    for prio in (P0, P1, P2, P3, P4):
        assert _sent(route(prio, [ALICE], PAIRS, _st())) == {"mobile_app_alice"}


def test_p2_does_not_announce_on_unknown_occupancy_or_unknown_presence():
    r = route(P2, [KITCHEN_SPK], PAIRS, _st(binary_sensor__kitchen_mmwave="unavailable"))
    assert not r.targets and "occupancy unknown" in _why(r, KITCHEN_SPK)
    r = route(P2, [KITCHEN_SPK], PAIRS, _st(person__alice="unknown", person__bob="not_home"))
    assert not r.targets and "nobody known to be home" in _why(r, KITCHEN_SPK)


def test_p2_with_no_people_configured_goes_by_occupancy_alone():
    pairs = Pairings(rooms=PAIRS.rooms)
    r = route(P2, [KITCHEN_SPK], pairs, _st())
    assert _sent(r) == {"alexa_media_kitchen"}


def test_room_with_one_sensor_on_is_occupied_and_all_off_is_empty():
    r = route(P2, [LOUNGE_TAB], PAIRS, _st(binary_sensor__lounge_motion="off",
                                           binary_sensor__lounge_occupancy="on"))
    assert r.targets
    r = route(P2, [LOUNGE_TAB], PAIRS, _st(binary_sensor__lounge_motion="off"))
    assert not r.targets and "empty" in _why(r, LOUNGE_TAB)


def test_a_zone_name_counts_as_away_and_home_as_home():
    assert not route(P3, [ALICE], PAIRS, _st(person__alice="Work")).targets
    assert route(P3, [ALICE], PAIRS, _st(person__alice="home")).targets


def test_every_given_target_gets_one_decision_with_a_reason():
    r = route(P2, ALL, PAIRS, _st(binary_sensor__alice_iphone_focus="on"))
    assert [d.target for d in r.decisions] == [t.key for t in ALL]
    assert all(d.reason for d in r.decisions)
    assert r.summary == "P2: 4 sent, 1 skipped"


# --- the HA stub: reading the states ----------------------------------------------------

async def test_read_states_reads_each_entity_from_its_instance(fake_ha, instance):
    fake_ha.states = {"person.alice": "home", ALICE_FOCUS: "on",
                      "binary_sensor.kitchen_mmwave": "off"}
    s = await read_states({"home": instance}, PAIRS)
    assert s[("home", "person.alice")] == "home"
    assert s[("home", ALICE_FOCUS)] == "on"
    assert s[("home", "binary_sensor.kitchen_mmwave")] == "off"
    assert s[("home", BOB_DND)] is None                    # 404: not in HA
    assert all(p.startswith("/api/states/") for p in fake_ha.state_reads)


async def test_read_states_errors_read_as_unknown(fake_ha, instance):
    fake_ha.states = {"person.alice": "home"}
    fake_ha.states_fail = True
    s = await read_states({"home": instance}, PAIRS)
    assert s[("home", "person.alice")] is None
    s = await read_states({}, PAIRS)                       # instance gone
    assert s[("home", "person.alice")] is None


# --- through the Notifier ------------------------------------------------------------------

def _templates():
    t = Templates()
    t.register(Event("grid_down", "Grid down on {gateway}", "Running on battery."),
               Event("ok_to_charge", "Charge?", "OK to charge from the grid?"))
    return t


class Time:
    """A fake clock and sleep: a sleep returns only when the test advances past it."""

    def __init__(self):
        self.now = 1000.0
        self._sleepers: list[tuple[float, asyncio.Future]] = []

    def clock(self):
        return self.now

    async def sleep(self, s):
        fut = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + s, fut))
        await fut

    async def advance(self, s):
        await asyncio.sleep(0.01)           # let a task just started reach its sleep
        self.now += s
        for due, fut in list(self._sleepers):
            if due <= self.now and not fut.done():
                fut.set_result(None)
                self._sleepers.remove((due, fut))
        for _ in range(10):                 # the step's reads, send and ledger thread
            await asyncio.sleep(0.01)


def _notifier(instance, ledger, fake_ha, time=None, **kw):
    from franklinwh_ha_notify import Requests
    reqs = Requests(clock=time.clock) if time else None
    router = Router(PAIRS, sleep=time.sleep if time else asyncio.sleep)
    return Notifier({"home": instance}, ledger, _templates(), routing=router, requests=reqs, **kw)


def _routed(ledger):
    return [r for r in ledger.recent() if r["direction"] == "ROUTED"]


async def test_notify_without_priority_is_unchanged_and_reads_nothing(fake_ha, instance, ledger):
    fake_ha.states = {ALICE_FOCUS: "on"}
    n = _notifier(instance, ledger, fake_ha)
    res = await n.notify("grid_down", [ALICE], gateway="Home")
    assert res.delivered == 1 and not fake_ha.state_reads and not _routed(ledger)


async def test_notify_with_priority_but_no_router_is_unchanged(fake_ha, instance, ledger):
    n = Notifier({"home": instance}, ledger, _templates())
    res = await n.notify("grid_down", [ALICE], gateway="Home", priority=P4)
    assert res.delivered == 1 and not fake_ha.state_reads and not _routed(ledger)


async def test_notify_routes_and_records_who_was_skipped_and_why(fake_ha, instance, ledger):
    fake_ha.states = dict(CALM, **{ALICE_FOCUS: "on"})
    n = _notifier(instance, ledger, fake_ha)
    res = await n.notify("grid_down", [ALICE, BOB, KITCHEN_SPK], gateway="Home", priority=P2)
    assert {s for s, _ in fake_ha.sent} == {"mobile_app_bob", "alexa_media_kitchen"}
    assert res.delivered == 2
    [row] = _routed(ledger)
    assert row["status"] == "P2: 2 sent, 1 skipped" and row["event"] == "grid_down"
    alice = next(d for d in row["detail"] if d["target"] == ALICE.key)
    assert alice["sent"] is False and "Do Not Disturb on" in alice["reason"]


async def test_notify_with_everyone_skipped_is_recorded(fake_ha, instance, ledger):
    fake_ha.states = dict(CALM, **{ALICE_FOCUS: "on"})
    n = _notifier(instance, ledger, fake_ha)
    res = await n.notify("grid_down", [ALICE], gateway="Home", priority=P3)
    assert res.total == 0 and not fake_ha.sent
    assert ledger.recent()[0]["status"] == "every target skipped by routing"


async def test_p1_through_the_notifier_when_ha_is_down_still_sends(fake_ha, instance, ledger):
    fake_ha.states_fail = True
    n = _notifier(instance, ledger, fake_ha)
    res = await n.notify("grid_down", [ALICE, KITCHEN_SPK], gateway="Home", priority=P1)
    assert res.delivered == 2


# --- escalation, with a fake clock ---------------------------------------------------------

def _buttons():
    return [Button(YES, "Yes"), Button(NO, "No")]


def _rid(fake_ha):
    return fake_ha.sent[0][1]["data"]["actions"][0]["action"].rsplit("_", 1)[1]


async def test_escalation_phone_then_occupied_rooms_then_all_speakers(fake_ha, instance, ledger):
    t = Time()
    fake_ha.states = dict(CALM, **{"binary_sensor.kitchen_mmwave": "off"})
    n = _notifier(instance, ledger, fake_ha, t)
    req = await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=3600, priority=P1,
                      escalate=Escalation(after_s=600))
    assert req is not None and [s for s, _ in fake_ha.sent] == ["mobile_app_alice"]
    await t.advance(599)
    assert len(fake_ha.sent) == 1
    await t.advance(1)                                     # step 1: occupied room(s)
    assert [s for s, _ in fake_ha.sent][1:] == ["mobile_app_lounge_tablet"]
    await t.advance(600)                                   # step 2: every speaker
    assert [s for s, _ in fake_ha.sent][2:] == ["alexa_media_kitchen"]
    # the tablet can show buttons, and they answer the same request
    assert fake_ha.sent[1][1]["data"]["actions"][0]["action"].endswith(req.id)
    steps = [r["status"] for r in _routed(ledger)]
    assert any("escalation step 1" in s for s in steps)
    assert any("escalation step 2" in s for s in steps)
    await n.close()


async def test_escalation_stops_on_acknowledge(fake_ha, instance, ledger):
    t = Time()
    fake_ha.states = dict(CALM)
    n = _notifier(instance, ledger, fake_ha, t)
    n.listen()
    await asyncio.wait_for(fake_ha.subscribed.wait(), 5)
    req = await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=3600, priority=P0,
                      escalate=Escalation(after_s=300))
    await fake_ha.tap(f"FWH_YES_{req.id}")
    for _ in range(100):
        if n.requests.get(req.id).answer:
            break
        await asyncio.sleep(0.02)
    await t.advance(300)
    await t.advance(300)
    assert [s for s, _ in fake_ha.sent] == ["mobile_app_alice"]
    assert any("acknowledged" in (r["status"] or "") for r in _routed(ledger))
    await n.close()


async def test_escalation_stops_when_the_request_expires(fake_ha, instance, ledger):
    t = Time()
    fake_ha.states = dict(CALM)
    n = _notifier(instance, ledger, fake_ha, t)
    await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=500, priority=P1,
                escalate=Escalation(after_s=600))
    await t.advance(600)
    assert len(fake_ha.sent) == 1
    assert any("expired" in (r["status"] or "") for r in _routed(ledger))
    await n.close()


async def test_p2_escalation_stops_at_occupied_rooms(fake_ha, instance, ledger):
    t = Time()
    fake_ha.states = dict(CALM, **{"binary_sensor.kitchen_mmwave": "off"})
    n = _notifier(instance, ledger, fake_ha, t)
    await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=3600, priority=P2,
                escalate=Escalation(after_s=60))
    await t.advance(60)
    await t.advance(60)
    await t.advance(60)
    assert [s for s, _ in fake_ha.sent] == ["mobile_app_alice", "mobile_app_lounge_tablet"]
    await n.close()


async def test_p3_escalation_announces_nothing(fake_ha, instance, ledger):
    t = Time()
    fake_ha.states = dict(CALM)
    n = _notifier(instance, ledger, fake_ha, t)
    await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=3600, priority=P3,
                escalate=Escalation(after_s=60))
    for _ in range(3):
        await t.advance(60)
    assert [s for s, _ in fake_ha.sent] == ["mobile_app_alice"]
    await n.close()


async def test_escalation_reads_occupancy_again_at_each_step(fake_ha, instance, ledger):
    t = Time()
    fake_ha.states = dict(CALM, **{"binary_sensor.kitchen_mmwave": "off",
                                   "binary_sensor.lounge_motion": "off"})
    n = _notifier(instance, ledger, fake_ha, t)
    await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=3600, priority=P2,
                escalate=Escalation(after_s=60))
    fake_ha.states["binary_sensor.kitchen_mmwave"] = "on"          # someone walks in
    await t.advance(60)
    assert [s for s, _ in fake_ha.sent] == ["mobile_app_alice", "alexa_media_kitchen"]
    await n.close()


async def test_close_cancels_escalation(fake_ha, instance, ledger):
    t = Time()
    fake_ha.states = dict(CALM)
    n = _notifier(instance, ledger, fake_ha, t)
    await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=3600, priority=P1,
                escalate=Escalation(after_s=60))
    await n.close()
    await t.advance(600)
    assert len(fake_ha.sent) == 1


async def test_escalation_needs_a_router_and_a_priority(fake_ha, instance, ledger):
    n = Notifier({"home": instance}, ledger, _templates())
    with pytest.raises(ValueError):
        await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=60, priority=P1,
                    escalate=Escalation(after_s=60))
    n = _notifier(instance, ledger, fake_ha)
    with pytest.raises(ValueError):
        await n.ask("ok_to_charge", [ALICE], _buttons(), ttl_s=60,
                    escalate=Escalation(after_s=60))


async def test_ask_with_every_phone_on_dnd_at_p2_sends_nothing(fake_ha, instance, ledger):
    fake_ha.states = dict(CALM, **{ALICE_FOCUS: "on", BOB_DND: "total_silence"})
    n = _notifier(instance, ledger, fake_ha)
    req = await n.ask("ok_to_charge", [ALICE, BOB], _buttons(), ttl_s=60, priority=P2)
    assert req is None and not fake_ha.sent and not n.pending()
    assert _routed(ledger)


async def test_ask_and_wait_routes_too(fake_ha, instance, ledger):
    fake_ha.states = dict(CALM, **{ALICE_FOCUS: "on"})
    n = _notifier(instance, ledger, fake_ha)
    ans = await n.ask_and_wait("ok_to_charge", [ALICE, BOB], _buttons(), timeout_s=0.05,
                               priority=P2)
    assert ans.timed_out and [s for s, _ in fake_ha.sent] == ["mobile_app_bob"]


# --- docs -------------------------------------------------------------------------------------

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_docs_describe_the_routing():
    readme = (ROOT / "README.md").read_text()
    design = (ROOT / "docs/DESIGN.md").read_text()
    changelog = (ROOT / "CHANGELOG.md").read_text()
    assert "Pairings(" in readme and "Escalation(" in readme
    assert "Presence- and Do-Not-Disturb-aware routing" in design
    assert "## [0.2.0]" in changelog
