"""A link button or tap target per HA instance: a page that exists on one instance only
(an add-on's /app/<slug>) is sent only to Companion targets on that instance."""
import json
import sqlite3

import httpx

from franklinwh_ha_notify import YES, Button, HAInstance, Requests, Target, payload, send

RID = "0123456789abcdef"
ADDON = "/app/fwh_dc#scheduler"
HA_PAGE = "/energy"


def _instance(iid, sent):
    def handle(req: httpx.Request) -> httpx.Response:
        sent.append((iid, req.url.path.rsplit("/", 1)[1], json.loads(req.content)))
        return httpx.Response(200, json=[])
    return HAInstance(iid, f"http://{iid}", "t", transport=httpx.MockTransport(handle))


def _two():
    sent = []
    return sent, {"self": _instance("self", sent), "cabin": _instance("cabin", sent)}


HERE = Target("self", "mobile_app_pixel", "Pixel")
THERE = Target("cabin", "mobile_app_iphone", "iPhone")
MAIL = Target("cabin", "email_me", "Email")


def _by_instance(sent):
    return {iid: body for iid, svc, body in sent if svc.startswith("mobile_app_")}


async def test_a_url_mapping_goes_only_to_the_instances_it_names():
    sent, inst = _two()
    await send(inst, [HERE, THERE, MAIL], "T", "M", url={"self": ADDON})
    got = _by_instance(sent)
    assert got["self"]["data"] == {"url": ADDON, "clickAction": ADDON}
    assert json.dumps(got["cabin"]) == '{"title": "T", "message": "M"}'
    assert all("data" not in b for i, s, b in sent if s == "email_me")


async def test_a_plain_url_still_goes_to_every_instance():
    sent, inst = _two()
    await send(inst, [HERE, THERE], "T", "M", url=HA_PAGE)
    assert {i: b["data"]["url"] for i, b in _by_instance(sent).items()} == \
        {"self": HA_PAGE, "cabin": HA_PAGE}


async def test_a_link_button_limited_to_instances_reaches_only_those():
    sent, inst = _two()
    buttons = [Button(YES, "Yes"), Button.link("Open Scheduler", ADDON, instances=["self"])]
    await send(inst, [HERE, THERE], "T", "M", buttons, RID, url={"self": ADDON})
    got = _by_instance(sent)
    assert got["self"]["data"]["actions"] == [
        {"action": f"FWH_YES_{RID}", "title": "Yes"},
        {"action": "URI", "title": "Open Scheduler", "uri": ADDON}]
    assert json.dumps(got["cabin"]) == (
        '{"title": "T", "message": "M", "data": {"actions": ['
        '{"action": "FWH_YES_0123456789abcdef", "title": "Yes"}], '
        '"tag": "fwh_0123456789abcdef"}}')


async def test_an_unlimited_link_button_reaches_every_instance():
    sent, inst = _two()
    buttons = [Button(YES, "Yes"), Button.link("Open in Home Assistant", HA_PAGE)]
    await send(inst, [HERE, THERE], "T", "M", buttons, RID)
    assert all(len(b["data"]["actions"]) == 2 for b in _by_instance(sent).values())


def test_an_unlimited_link_button_renders_byte_identically():
    p = payload("T", "M", [Button.link("Open", ADDON)], RID)
    assert json.dumps(p) == (
        '{"title": "T", "message": "M", "data": {"actions": ['
        '{"action": "URI", "title": "Open", "uri": "/app/fwh_dc#scheduler"}], '
        '"tag": "fwh_0123456789abcdef"}}')


def test_a_limited_link_button_survives_a_restart():
    db = sqlite3.connect(":memory:")
    b = [Button(YES, "Yes"), Button.link("Open", ADDON, instances=["self"])]
    req = Requests.persistent(db).open("x", b, ttl_s=60)
    again = Requests.persistent(db).get(req.id)
    assert again.buttons == tuple(b)
    assert again.buttons[1].instances == ("self",)
    assert again.verbs == {YES}


def test_a_request_stored_before_instances_existed_still_loads():
    db = sqlite3.connect(":memory:")
    Requests.persistent(db)
    db.execute("INSERT INTO notify_requests (id, event, gateway, buttons, expires_at, meta,"
               " used) VALUES (?,?,?,?,?,?,0)",
               (RID, "x", None, json.dumps([{"verb": "", "title": "Open", "reply": False,
                                             "uri": ADDON}]), 9e12, "{}"))
    db.commit()
    assert Requests.persistent(db).get(RID).buttons == (Button.link("Open", ADDON),)


# --- link buttons on a plain notification (no answer buttons) ----------------------------

def test_link_buttons_alone_render_without_a_request():
    p = payload("T", "M", [Button.link("Open in Home Assistant", HA_PAGE)])
    assert json.dumps(p) == (
        '{"title": "T", "message": "M", "data": {"actions": ['
        '{"action": "URI", "title": "Open in Home Assistant", "uri": "/energy"}]}}')
    assert "data" not in payload("T", "M", [Button(YES, "Yes")])     # an answer needs a request
    assert "data" not in payload("T", "M", [Button.link("Open", HA_PAGE)], with_buttons=False)


async def test_notify_sends_its_links_per_instance(ledger):
    from franklinwh_ha_notify import Event, Notifier, Templates
    sent, inst = _two()
    t = Templates()
    t.register(Event("x", "T", "M"))
    n = Notifier(inst, ledger, t)
    await n.notify("x", [HERE, THERE, MAIL], url={"self": ADDON},
                   links=[Button.link("Open Scheduler", ADDON, instances=["self"])])
    got = _by_instance(sent)
    assert got["self"]["data"] == {
        "actions": [{"action": "URI", "title": "Open Scheduler", "uri": ADDON}],
        "url": ADDON, "clickAction": ADDON}
    assert "data" not in got["cabin"]
    assert all("data" not in b for i, s, b in sent if s == "email_me")


async def test_notify_refuses_an_answer_button_as_a_link(ledger):
    import pytest
    from franklinwh_ha_notify import Notifier, Templates
    n = Notifier({}, ledger, Templates())
    with pytest.raises(ValueError):
        await n.notify("x", [HERE], links=[Button(YES, "Yes")])
