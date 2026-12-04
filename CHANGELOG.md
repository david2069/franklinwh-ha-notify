# Changelog

## [Unreleased]

## [0.4.0] — 2026-12-04

### Added
- **Link buttons and tap targets per HA instance.** A page may exist on one instance only
  (an add-on's `/app/<slug>`). `url=` on `notify`, `ask`, `ask_and_wait` and `send` now
  also takes a mapping of instance id to page; an instance it doesn't name gets no tap
  target. `Button.link(title, uri, instances=[...])` goes only to Companion targets on
  those instances; without `instances` it goes to every one, as before. Escalation keeps
  both rules. A plain `url` and an unlimited link button render byte for byte as in 0.3.0.
  A request stored by 0.3.0 still loads; one stored by 0.4.0 with a limited link button
  doesn't load in 0.3.0.
- **Link buttons on a plain notification.** `notify(..., links=[Button.link(...)])` adds
  link buttons to a notification nobody answers (no request, no `tag`). Only link buttons:
  an answer button raises `ValueError` (use `ask`).

### Docs
- README: keeping a page to one instance, with an example.

## [0.3.0] — 2026-12-04

### Added
- **Link buttons and a tap target: open a page from a notification (#15).**
  `Button.link(title, uri)` renders as `{"action": "URI", "title": ..., "uri": ...}` in
  `data.actions`; it opens the page and no answer comes back (it isn't one of the request's
  verbs). `url=` on `notify`, `ask` and `ask_and_wait` (and `payload` / `send`) sets
  `data.url` (iOS) and `data.clickAction` (Android), so a tap on the notification opens
  that page; escalation sends the same `url`. Both go only to Companion targets. Payloads
  without them are unchanged, byte for byte.

### Docs
- README: opening a page, with an example.

## [0.2.0] — 2026-12-02

### Added
- **Presence- and Do-Not-Disturb-aware routing, with gradual escalation (#13).** Off until
  configured: `Notifier(..., routing=Router(pairings))` and a `priority` (`P0`–`P4`) on
  `notify`, `ask` and `ask_and_wait`. The bridge supplies the `Pairings`: `person.*`
  entities for who's home; each phone's target with its Companion DND sensor (iOS
  `binary_sensor.<phone>_focus`, Android `sensor.<phone>_do_not_disturb_sensor`) and its
  owner's `person.*`; each room's occupancy, motion or mmWave sensors with its speaker or
  tablet targets. P0–P1 reach phones through DND and are announced in occupied rooms; P2
  skips phones on DND and is announced only in an occupied room with someone home; P3–P4
  skip phones on DND or away and are never announced. A target in no pairing is sent as
  before.
- **Escalation, opt in per ask:** `ask(..., escalate=Escalation(after_s=300))`: phone, then
  (no answer) the occupied rooms, then every room (P0–P1). It stops on any answer, on
  expiry, or on `close()`, and reads the sensors again at each step.
- Unknown or unavailable states never suppress P0–P1.
- Every routing decision is a `ROUTED` ledger row: per target, sent or skipped, and why.
- `route()` (pure) and `read_states()` (HA REST, `GET /api/states/<entity>`) for a
  bridge's settings page or tests.

### Docs
- README: configuring the pairings, with an example. DESIGN.md: the decision.

## [0.1.4] — 2026-11-07

Fixes from a peer review.

### Fixed
- **Two `wait()`s on one request both get the answer.** A second wait replaced the
  first's future, and the first's clean-up removed the second's. Each request now keeps
  a list of waiters; an answer resolves them all and each removes only its own.
- **An ask no phone received is discarded.** `Notifier.ask` returned None but left the
  request open (and, with persistent requests, in `notify_requests`), so `pending()`
  listed it. New `Requests.discard` / `adiscard`.
- **A tap handler runs in its own task.** The listener awaited it inline, so a handler
  that called `ask_and_wait` couldn't receive its own answer on that instance until the
  timeout. Running tasks are held until done; a failing one is logged and the socket stays.
  Taps still resolve in arrival order, but the ledger rows of taps handled at the same
  time may be written in either order.
- **A malformed tap event no longer drops the socket.** A non-string `action` (or an
  event without `data`) raised outside the handler's guard; it is now ignored.
- **The listener checks the `subscribe_events` result.** A refused subscription is now
  an error (`SubscribeError`, in `last_error`) with a retry, not a silent `connected`.
- **Back-off starts again after a session that was connected** and then failed, instead
  of carrying on from the last failure's step.
- **`close()` takes the notifier's lock**, so an `add_instance` in progress can't start a
  listener that outlives it.
- **A template typo such as `{x.y}`, `{x[k]}` or `{0}` sends the text as written**, as
  documented, instead of raising.
- **A send with no targets is recorded as SKIPPED ("no targets")**, as the ledger docs
  say, not ERROR (#4).

### Docs
- README: the ledger's connection is opened with `check_same_thread=False` (the ledger
  writes on a worker thread; the `Ledger` docstring now says so), the example imports
  `os`, and `ask()` returning None is handled before using `req.id`.

## [0.1.3] — 2026-11-04

### Added
- **Add, change or remove an HA instance on a running `Notifier` (#5).**
  `await n.add_instance(instance)` adds an instance, or replaces the one with the same id;
  while the notifier is listening, a new instance gets its tap listener at once, and a
  changed URL or token restarts that listener so it signs in again (a name change keeps
  the connection). The token is compared as `bearer()` gives it now against what the
  listener last signed in with, so a token callable that reads the bridge's store works;
  `Listener.token_used` holds that last token. `await n.remove_instance(instance_id)` removes it and closes its
  listener. `await n.set_instances(dict)` syncs to a whole set. `listener_status()` shows
  the change straight away. Before this, an instance added in a bridge's UI received
  sends but no taps until the bridge restarted.

## [0.1.2] — 2026-11-04

### Added
- **Requests that survive a restart (#6).** `Notifier(..., requests=Requests.persistent(conn))`
  keeps open requests in the `notify_requests` table as well as in memory. Opening,
  answering and purging write through (off the event loop from `Notifier`, through the new
  `Requests.aopen` / `aresolve`), and construction loads the rows still held. A tap inside
  the TTL after a restart resolves to the original request and runs its `on()` handler; a
  tap after expiry is still recorded as expired. In memory stays the default.
- `SCHEMA_VERSION` is 2: `SCHEMA` adds `notify_requests`. It only adds, so a bridge on
  version 1 migrates by applying `SCHEMA` again. `Requests.persistent(conn, create=False)`
  leaves the table to that migration.
- `Notifier.pending(event=None)`: requests still open, and answered ones nobody has collected.
- `Notifier.wait(request, timeout_s)`: the waiting half of `ask_and_wait`, with the same
  "no reply" ledger row. It waits no longer than the request has left, times out at once
  for a request that expired unanswered, and returns an answer already given.
  `ask_and_wait` is now `ask` + `wait`.

## [0.1.1] — 2026-10-31

### Fixed
- **Ledger writes no longer block the event loop.** `Notifier` records through the new
  `Ledger.arecord`, which writes on a worker thread. Old rows are pruned at most once an
  hour instead of on every insert.
- **The bridge can own the ledger's schema.** `Ledger(conn, create=False)` creates no
  table, for a bridge whose schema changes only through its own migrations. It applies
  the exported `SCHEMA` (version `SCHEMA_VERSION`) itself.

Both were found by the Modbus bridge's review.

### Docs
- `docs/DESIGN.md`: the approved design, decisions, scope against FWHAI, the tap diagram and the plan.

## [0.1.0] — 2026-10-31

### Added
- First release, built to the design approved for the FranklinWH bridges (direct-connect-bridge #374):
  - target discovery per HA instance, marking which targets can show buttons;
  - sending to many targets with a delivery count;
  - tap listener over HA's WebSocket, with reconnect and back-off;
  - single-use, expiring requests, with an event-driven wait and timeout;
  - per-event templates with variables and reset;
  - a SQLite ledger of every send and tap, kept for a number of days;
  - the `Notifier` that ties them together.
