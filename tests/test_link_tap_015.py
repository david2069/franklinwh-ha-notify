"""#15: a link button opens a page; a tap on the notification opens a page."""
import asyncio
import json
import sqlite3

from franklinwh_ha_notify import (NO, YES, Button, Event, Notifier, Requests, Target, Templates,
                                  payload)
from franklinwh_ha_notify.listener import tap_from_event

PHONE = Target("home", "mobile_app_pixel", "Pixel")
EMAIL = Target("home", "email_me", "Email")
RID = "0123456789abcdef"
PAGE = "/app/fwh_dc#network/wifi"


def _notifier(instance, ledger, requests=None):
    t = Templates()
    t.register(Event("wifi", "Wi-Fi paused on {gateway}", "Open Network?"))
    return Notifier({"home": instance}, ledger, t, requests=requests)


async def _until(cond, n=250):
    for _ in range(n):
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


# --- unchanged when not used -------------------------------------------------------------

def test_payloads_without_a_link_or_url_are_byte_identical():
    b = [Button(YES, "Yes"), Button("REPLY", "Reply", reply=True)]
    assert json.dumps(payload("T", "M")) == '{"title": "T", "message": "M"}'
    assert json.dumps(payload("T", "M", b, RID)) == (
        '{"title": "T", "message": "M", "data": {"actions": ['
        '{"action": "FWH_YES_0123456789abcdef", "title": "Yes"}, '
        '{"action": "FWH_REPLY_0123456789abcdef", "title": "Reply", "behavior": "textInput"}], '
        '"tag": "fwh_0123456789abcdef"}}')
    assert json.dumps(payload("T", "M", b, RID, with_buttons=False)) == \
        '{"title": "T", "message": "M"}'


# --- link button -------------------------------------------------------------------------

def test_a_link_button_renders_as_a_uri_action():
    p = payload("T", "M", [Button(YES, "Yes"), Button.link("Open Network", PAGE)], RID)
    assert p["data"]["actions"] == [
        {"action": "FWH_YES_0123456789abcdef", "title": "Yes"},
        {"action": "URI", "title": "Open Network", "uri": PAGE},
    ]


def test_a_link_button_is_not_a_verb_a_tap_can_answer():
    r = Requests()
    req = r.open("wifi", [Button(YES, "Yes"), Button.link("Open", PAGE)], ttl_s=60)
    assert req.verbs == {YES}
    assert tap_from_event("home", {"action": "URI"}) is None
    assert r.resolve("", req.id).status == "not-allowed"


def test_a_link_button_survives_a_restart():
    db = sqlite3.connect(":memory:")
    req = Requests.persistent(db).open("wifi", [Button(NO, "No"), Button.link("Open", PAGE)],
                                       ttl_s=60)
    again = Requests.persistent(db).get(req.id)
    assert again.buttons == (Button(NO, "No"), Button.link("Open", PAGE))
    assert again.verbs == {NO}


async def test_a_link_button_tap_brings_no_reply(instance, fake_ha, ledger):
    n = _notifier(instance, ledger)
    n.listen()
    await asyncio.wait_for(fake_ha.subscribed.wait(), 5)
    req = await n.ask("wifi", [PHONE], [Button(YES, "Resume"), Button.link("Open", PAGE)],
                      ttl_s=60, gateway="Home")
    assert fake_ha.sent[0][1]["data"]["actions"][1] == {"action": "URI", "title": "Open",
                                                       "uri": PAGE}
    await fake_ha.tap("URI")                        # what the phone would echo, if anything
    await fake_ha.tap(f"FWH_YES_{req.id}")
    assert await _until(lambda: any(r["direction"] == "RECEIVED" for r in ledger.recent()))
    await asyncio.sleep(0.05)
    got = [r for r in ledger.recent() if r["direction"] == "RECEIVED"]
    assert [r["detail"]["verb"] for r in got] == [YES]
    await n.close()


# --- tap target --------------------------------------------------------------------------

def test_a_url_is_the_tap_target_on_ios_and_android():
    p = payload("T", "M", url=PAGE)
    assert p["data"] == {"url": PAGE, "clickAction": PAGE}
    p = payload("T", "M", [Button(YES, "Yes")], RID, url=PAGE)
    assert p["data"]["url"] == p["data"]["clickAction"] == PAGE
    assert p["data"]["tag"] == f"fwh_{RID}" and len(p["data"]["actions"]) == 1


def test_a_url_goes_only_to_companion_targets():
    assert "data" not in payload("T", "M", url=PAGE, with_buttons=False)


async def test_notify_and_ask_send_the_url(instance, fake_ha, ledger):
    n = _notifier(instance, ledger)
    await n.notify("wifi", [PHONE, EMAIL], gateway="Home", url=PAGE)
    sent = dict(fake_ha.sent)
    assert sent["mobile_app_pixel"]["data"] == {"url": PAGE, "clickAction": PAGE}
    assert "data" not in sent["email_me"]
    fake_ha.sent.clear()
    await n.ask("wifi", [PHONE], [Button(YES, "Resume")], ttl_s=60, gateway="Home", url=PAGE)
    assert fake_ha.sent[0][1]["data"]["clickAction"] == PAGE


async def test_escalation_sends_the_same_url(fake_ha, instance, ledger):
    from franklinwh_ha_notify import P1, Escalation
    from test_routing_020 import ALICE, CALM, Time, _notifier as _routed_notifier
    t = Time()
    fake_ha.states = dict(CALM, **{"binary_sensor.kitchen_mmwave": "off"})
    n = _routed_notifier(instance, ledger, fake_ha, t)
    await n.ask("ok_to_charge", [ALICE], [Button(YES, "Yes")], ttl_s=3600, priority=P1,
                escalate=Escalation(after_s=600), url=PAGE)
    await t.advance(600)                                   # step 1: the lounge tablet
    assert [s for s, _ in fake_ha.sent] == ["mobile_app_alice", "mobile_app_lounge_tablet"]
    assert all(b["data"]["url"] == PAGE for _, b in fake_ha.sent)
    await n.close()
