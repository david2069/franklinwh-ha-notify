"""Sending one notification to many targets.

The payload follows what works on both Companion apps: ``data.actions`` for buttons and
nothing nested under ``data.push`` (FWHAI found nested push options break the iOS action
category). Targets that can't show buttons get the text only.

A link button is ``{"action": "URI", "title": ..., "uri": ...}``; link buttons alone (a
notification nobody answers) need no request. A ``url`` is where a tap
on the notification itself goes: ``data.url`` (iOS) and ``data.clickAction`` (Android).

A page may exist on some HA instances only (an add-on's ``/app/<slug>``). ``url`` may then
be a mapping of instance id to page, and a link button may name its ``instances``: a target
on any other instance gets neither.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field

from .actions import Button, action_id
from .ha import HAInstance
from .targets import Target


def payload(title: str, message: str, buttons: list[Button] | None = None,
            request_id: str | None = None, with_buttons: bool = True,
            url: str | None = None) -> dict:
    p: dict = {"title": title, "message": message}
    links_only = bool(buttons) and all(b.uri is not None for b in buttons)
    if buttons and (request_id or links_only) and with_buttons:
        acts = []
        for b in buttons:
            if b.uri is not None:
                acts.append({"action": "URI", "title": b.title, "uri": b.uri})
                continue
            a = {"action": action_id(b.verb, request_id), "title": b.title}
            if b.reply:
                a["behavior"] = "textInput"
            acts.append(a)
        p["data"] = {"actions": acts}
        if request_id:
            p["data"]["tag"] = f"fwh_{request_id}"
    if url and with_buttons:
        p.setdefault("data", {}).update(url=url, clickAction=url)
    return p


def for_instance(instance_id: str, buttons: list[Button] | None,
                 url: str | Mapping[str, str] | None) -> tuple[list[Button] | None, str | None]:
    """The buttons and tap target for a target on ``instance_id``: link buttons limited to
    other instances dropped, a per-instance ``url`` looked up."""
    if isinstance(url, Mapping):
        url = url.get(instance_id)
    if buttons:
        buttons = [b for b in buttons if b.instances is None or instance_id in b.instances]
    return buttons, url


@dataclass
class Delivery:
    target: str
    ok: bool
    error: str = ""


@dataclass
class SendResult:
    deliveries: list[Delivery] = field(default_factory=list)

    @property
    def delivered(self) -> int:
        return sum(d.ok for d in self.deliveries)

    @property
    def total(self) -> int:
        return len(self.deliveries)

    @property
    def summary(self) -> str:
        if not self.total:
            return "no targets"
        return f"{self.delivered}/{self.total} delivered"


async def _one(ha: HAInstance, t: Target, body: dict) -> Delivery:
    try:
        async with ha.client() as c:
            r = await c.post(f"/api/services/notify/{t.service}", json=body)
        if r.status_code in (200, 201):
            return Delivery(t.key, True)
        return Delivery(t.key, False, f"HTTP {r.status_code}")
    except Exception as e:  # noqa: BLE001 — one target's failure never stops the others
        return Delivery(t.key, False, f"{type(e).__name__}: {e}")


async def send(instances: dict[str, HAInstance], targets: list[Target], title: str,
               message: str, buttons: list[Button] | None = None,
               request_id: str | None = None,
               url: str | Mapping[str, str] | None = None) -> SendResult:
    jobs = []
    res = SendResult()
    for t in targets:
        ha = instances.get(t.instance_id)
        if ha is None:
            res.deliveries.append(Delivery(t.key, False, "unknown HA instance"))
            continue
        b, u = for_instance(t.instance_id, buttons, url)
        jobs.append(_one(ha, t, payload(title, message, b, request_id, t.buttons, u)))
    res.deliveries.extend(await asyncio.gather(*jobs))
    return res
