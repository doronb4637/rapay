# CLAUDE.md -- gsim

GSim (Generic Simulator): FastAPI + WebSocket API and a React/Tailwind desktop UI built on top of `core`. Users manage connections, compose and send messages through a schema-driven form, and watch live traffic. Cross-package rules are in the root `CLAUDE.md`.

## Core Commands

- Desktop app (port 8766, or a free one if taken; PyWebView window): `.venv/Scripts/python.exe -m gsim`.
- Headless API (docs at `http://127.0.0.1:8765/docs`): `.venv/Scripts/python.exe -m gsim --server`.
- UI dev server with hot reload (proxies `/api` and `/ws` to :8765, see `gsim/web/vite.config.js`): `cd gsim/web && npm install && npm run dev`.
- Production UI bundle (served at `/` from `gsim/web/ui_dist` when present): `cd gsim/web && npm run build`.
- Windows installer (UI -> PyInstaller onedir -> `dist/GSim-<version>-x64.msi`): `powershell -ExecutionPolicy Bypass -File scripts/build_installer.ps1`. Uses `.venv3.10`.
- `core`'s test suite must stay green: `.venv/Scripts/python.exe -m pytest` from the repo root. GSim's own tests are `gsim/tests` (unit-folder hosting, through the API).
- Isolation check, must print nothing: `grep -rn "^from core\|^import core" gsim --include=*.py | grep -v core_gateway`.
- Event Gen import check, must print only `core_gateway` lines: `grep -rn "^from eventgen\|^import eventgen" gsim --include=*.py`.
- Core-untouched check: `git status --porcelain core` shows only the authorised changes below; ask before anything new.

## Architecture & Tech Stack

### The one rule: `core/` is never modified
- No edits, monkey-patches or reaching into private attributes (e.g. `ConnectionManager._connections`). If `core` genuinely needs a change, ask the user first.
- Eight authorised exceptions so far, none a precedent: per-link namespaced IRS layouts; the global-registry removal (`@Definition`, per-connection `Interface`, `Connection.interface_for`); `core/IRS/_alias.py`; `fill()` and codec fixes (`core/IRS/{core,fields,bitfields}.py`, `core/tests/test_irs_fill.py`); `tools.general` loading a structures path from the path given; the ~1000-byte `SensorReport` example topic (`core/DDS/idl_types/Example/example_topics.py`, `example_interface.py`, `core/tests/test_dds.py`); a DDS participant ignoring itself, so a unit never receives its own samples (`core/connections/dds.py`); the public `DdsConnection.participant`, with its builtin discovery readers looked up at start (`core/connections/dds.py`, `core/tests/test_dds.py`).
- All `core` imports live in `gsim/core_gateway/`. `gsim/api/` and `gsim/web/` call only its public functions (`get_runtime()`, `list_messages()`, `message_schema()`, `build_payload()`, ...).
- GSim may import `eventgen` (it hosts it in-process), only from `core_gateway/`; `eventgen` never imports `gsim`. `core_gateway/units.py` is the one module that drives it, plus `eventgen.core_gateway.timing`, which GSim shares so one process holds one copy of its process-wide clock knobs.
- `core_gateway/bootstrap.py` is imported first and puts the repo root (not `core/`) on `sys.path`. `CORE_ROOT` is only a filesystem path for `CONFIGS_DIR`.
- `gsim/api/models.py` is where GSim may be stricter than `core` (Pydantic contract). It is not a licence to parse `core` internals.

### Stack and layout
- Tailwind v4 is CSS-first: there is no `tailwind.config.js`.

### Threading
- `core`'s API is blocking, so every core-touching route is plain `def` (runs in Starlette's threadpool). Only the `events.py` WebSocket handler is `async def`, and it does no core work.
- Inbound callbacks run on executor threads. `runtime.EventBus.publish` is callable from any thread and hops onto each subscriber's loop with `call_soon_threadsafe`.

### Schema and payloads
- `schema.py` introspects `Message._fields_` into `scalar`/`enum`/`struct`/`bitfield`/`array` kinds. Array length decides the kind: `None` is dynamic, a `str` is counted (sibling field), an `int` is fixed.
- `payloads.prepare_message` resolves the route via `registry.resolve_route` against the link's `Interface` (`record.interface_for(unit_name)`, straight from core's connection), applies a small pre-pass, then `from_dict(...).fill()`. `runtime.send()` and `PUT /behaviours` are its only callers. IRS's `fill()` owns defaults; do not reintroduce a second defaults table.
- The pre-pass owns three things: drop blank `""` inputs, pad/truncate fixed arrays to size, and derive counted-array counts from the list (never from the form).
- An enum with no `0` member is left unset (`None`). A non-zero value no member defines still raises. Bitfield enum bits decode to `None` with a deduped warning instead.
- Hand `send_message` a built message, not a dict, so the route lookup and `from_dict` are not repeated.
- `web/src/lib/schema.js` mirrors `fill()` only so forms start populated; the server re-normalises every payload and `fill()` wins on any disagreement.

### DDS
- A route key (`op_code` everywhere: gateway, API, UI, behaviour and filter keys) is an IRS opcode `int` or a DDS topic-name `str`, exactly as core's `send_message`/`handle_on_receive` take it. `routekey.route_label` makes `op_code_hex` (hex, or the topic name); the UI's `hex()` passes strings through.
- `ConnectionRecord` is the protocol seam: routes and the send path call `outgoing`/`incoming`/`outgoing_schema`/`incoming_schema`/`prepare`/`parse_route` and never branch on protocol. Unit code and peers are read from core's parsed config, never the raw dict (a DDS config names neither).
- `core_gateway/dds.py` is the only GSim module that touches `rti`, and only lazily. Schemas come from `type_support.dynamic_type` (bounds and dimensions live only there); samples go through Connext's JSON codec, so dataclass defaults own absence. Compare `TypeKind`s with `==`: it is unhashable and `in` returns False.
- DDS schemas add `string` and `bool` kinds, mark sequences `sequence: true`, and set `byte_view: false` (CDR is not the IRS layout the byte ruler mirrors). A DDS log entry's `namespace` is its Interface path.
- A `sequence<char>` (e.g. `T_ShortString`; Connext folds the alias away) is a `string` node with `chars: true`: `_prepare` splits it into Connext's one-char JSON list and `sample_to_dict` joins it back, so payloads, filters and mappings see text.
- IDL mode (`dds_idl` + `use_topics`, no Interface): core has no units, so `ConnectionRecord` shows one pseudo-peer `dds.IDL_PEER` (`"any"`, unit code 0) and `core_unit()` maps it back to core's `None`; no on-connect handlers. Its log `namespace` is `idl:<files>`. The modal always saves an explicit `use_topics` map, leaving out topics with both switches off; `GET /api/dds/topics` feeds the Topics window (`DdsTopicsModal.jsx`).
- A DDS connection's Links box shows no peer cards and no unitCode: while running it lists every topic with its remote publisher/subscriber counts (`GET /api/connections/{name}/dds/endpoints`, polled each second; discovery has no push). `dds.remote_endpoints` counts them from core's `participant` discovery readers. The sidebar's Connected units footer is hidden for DDS.
- `DdsConnectionCreate.to_core_config` omits `domain_id`/`qos_file` equal to core's defaults, so a saved session does not pin one install's absolute QoS path.

### Runtime
- `GSimRuntime` is a process-wide singleton. `_records` is GSim's source of truth; `ConnectionManager` is only a factory plus exit-time `shutdown_all()`. The manager has no removal and refuses any name it has seen, so each connection is registered there under `name#N`.
- Receive handlers: one callback per `(peer, opcode)`, closing over the peer's configured name (core's callback has no route context). Behaviour dispatch happens before `_log` and regardless of filters.
- An echo timeout makes core forget that peer's receive callbacks (`RouteTable.drop_unit`) and keep its on-connect callback, so the connect callback restores them (`_install_peer_receive_handlers(restoring=True)`), skipping any still registered: replacing a live one would open a gap in which a message has no owner. Without it a reconnected peer is received into nothing until Stop/Start.
- A running DDS connection's `as_dict()` lists every peer in `active_units`: DDS publishes whether or not a reader has matched, so the UI (dots, Send button) never waits for discovery. Behaviours' `on_connect` still reads core's real `active_units`.
- DDS has one receive route per topic in core, whichever side published, so `dds.incoming` lists a topic only under its first-listed publisher. Handlers, filters and `on_received` behaviours therefore get one route per topic and key it by that side. A received DDS row shows the RECEIVING connection's name as `unit_name` (DDS names no sender; read `A_sourceID` for that) and keeps the route side in `peer_name`.
- `auto_attributes` (`api.models.AutoAttributes`, the modal's Auto attributes tab) is a GSim-only key of a DDS config: saved with it, removed by `runtime.create` before core sees it. `runtime.sender` fills a blank (all-zero) `A_sourceID` with its `source_id` and, when `stamp_time` (default true), a 0,0 `A_timeOfDataGeneration` with the time of each fire. A value the form sets wins. 321 of the 322 PSM topics carry both fields.
- `LogEntry.payload` is always `to_dict()` in both directions. `LogEntry.unit_code` is the sending unit's code (ours on send, the peer's on receive); Inspector fetches schemas by it.
- Both console panes are process-wide, ordered by one global `seq`, with a `connection_name` per row. Per-connection scoping would hide half of every exchange.
- Clearing is server-side (`DELETE /api/logs/{direction}`), never resets `seq`, and the clicking client clears from the response. `App.refillLogs()` also runs on every reconnect snapshot.
- A connection's NAME is its identifier: unique (enforced in `runtime.create/replace`), URL-safe per `CONNECTION_NAME_PATTERN`, `import` reserved. Renaming changes identity.
- Edit is delete-then-recreate (`runtime.replace()`), so logs, behaviours and filters do not survive. A rename onto an existing name is refused before anything is torn down.
- `start()` installs handlers before `unit.start()`, so `handlers_installed` is tracked separately from `running`. Core's `close()` keeps callbacks, so `stop()` releases them explicitly (`_remove_handlers`).
- `unit.start()` can block indefinitely (core retries refused TCP connects forever). `runtime.start()` runs it on a background thread and waits `CONNECT_GRACE_SECONDS`; otherwise `record.connecting` is set and the result arrives as a `connection.state` event.
- `record.start_token` (bumped by `start`, `stop`, `delete`) lets `_finish_start` detect a superseded attempt and close a connection that came up after the user stopped it. Core cannot cancel the retry loop.
- `connecting` is separate from `running`; only the UI lights both and tints `connecting` amber.
- `index.html` is served `no-store` (`_WebFiles` in `api/app.py`) so a stale shell cannot pin old asset hashes.

### API contract
- `ConnectionCreate` is a union discriminated on `protocol`: `IrsConnectionCreate` (tcp/udp/multicast) or `DdsConnectionCreate` (`dds_interface` + `unit`, or `dds_idl` + `use_topics`; optional `domain_id`/`qos_file`).
- `IrsConnectionCreate.structures` is `min_length=1` (core requires it too and checks peer names/codes against it; the API edge gives the modal field-level errors). `_check_consistency` front-runs duplicate peer unit codes and an invalid `side` for the protocol.
- `to_core_config()` always passes a dict to `ConnectionManager.create()`, never a config name string.
- Create/edit modal narrows core on purpose: remote IP hidden for listening endpoints (pinned to `"0.0.0.0"`; Multicast keeps it as the group address), `Structures` always on the peer except multicast, and per-peer echo fields are explicit on `PeerSpec`.
- Save/Load round-trips the whole connection list. Import (`POST /api/connections/import`) bypasses `ConnectionCreate` and passes the raw config to `runtime.create()` so protocol-specific `extra` keys survive. Loading replaces all existing connections after one confirm.
- Native dialogs exist only under PyWebView; `--server` mode uses `api/routes/files.py` plus `FilePickerModal.jsx`. Both open at `paths.structures_start_dir()` / `CONFIGS_DIR`, and a structures file may live anywhere.
- Filters and behaviours are not written to the session file.

### Unit folders (Event Gen)
- A connection whose config is `{"unit_dir": path}` is a unit folder: `units.UnitHost` loads it with `eventgen.session.load_unit` + `build_runtime`, and the core connection it builds is `record.unit`, so Messages, Compose, the console and the state watcher treat it like any other. `record.host` marks it.
- Event Gen owns every receive route and the on-connect callback, so GSim installs no handlers on it (`start()` skips `_install_handlers`). `record.open_transport()` / `close_transport()` go through the `LinkRuntime`, which installs and releases its handlers around the transport.
- Its traffic reaches `_log` through `LinkRuntime.on_traffic`, so received filters apply. State writes and finished runs publish `unit.state` / `unit.run`; the UI never polls them. A run's `finished_at` is GSim's `wall_time()` (Event Gen's instants are `perf_counter`).
- GSim behaviours are refused on it (409): its use cases are its behaviour, and core allows one on-connect callback per unit.
- Edit is a reload. `replace()` loads the new folder before tearing anything down, so XML that no longer loads leaves the running unit alone. Save/Load writes `{"unit_dir": ...}` and Load re-creates it through the same `runtime.create()`.
- API: `POST /api/connections/unit`, `PUT /api/connections/{name}/unit`, and `api/routes/units.py` (`GET /api/units/{name}`, `PUT .../state/{var}`, `POST .../runs/{use_case}`). UI: `UnitModal.jsx`, `UnitPanel.jsx` (drawn above `LinkOverview` for a unit folder).

### Behaviours
- A behaviour is `trigger` (`immediate`, `on_connect`, `on_received`) x `mode` (`once`, `periodic`). All fire through `GSimRuntime.sender()`, the same path as the Send button. `kind="periodic"` is the legacy spelling of immediate+periodic.
- Do not use core's `Connection.periodic_sending`: it bypasses `runtime._log` (silent Sent pane), encodes once, and is no faster (Windows timer tick).
- Key rules by route AND trigger. Two `immediate` periodic schedules on one route must collide. `PUT` is an upsert on the whole key.
- Active means `enabled AND connection running`, decided only in `BehaviourEngine._sync`. For reactive rules, active means armed and listening.
- A failing tick never kills the schedule. Publish error state only on change, never per tick.
- `runtime.stop()` pauses behaviours before closing the transport. Workers re-seed `actual_hz` themselves; a stopped worker must not touch counters.
- Sub-15 ms timing: pace against absolute deadlines (overruns skip and realign, counted in `missed_ticks`), sleep via `eventgen.core_gateway.timing` only, and timestamp with `timing.wall_time()`, never `time.time()`.
- `runtime.sender()` builds the message once per worker; `payload_version` invalidates the cached `PreparedSend`.
- `on_received` hooks the existing per-route receive callback; `on_connect` hooks `unit.handle_on_connect` and also fires for an already-connected peer (via `is_unit_connected`), since core does not fire retroactively.
- Conditions: one `Condition` type in `fieldpath.py` shared by filters and behaviours. Delays: one daemon heap thread in `delay.py`, never a `Timer` per firing.
- Mappings never mutate the configured payload, skip an absent source, and require the same kind at both ends, checked in `routes/behaviours.py`.
- Deleting or editing a connection drops its behaviours.

### Console and filters
- The console streams every message, batched and never sampled; a rate limit was tried and reverted because it made 1 ms schedules read as 16 ms. Coalescing happens in `api/routes/events.py` and `_coalesce` merges only consecutive message events.
- Received filters are the only permitted loss: user-authored, per-message, counted (`hits`, `dropped`, `logged`, `dropped_by_change`). They run server-side at the top of `_log`, before `next(self._seq)`. A dropped message is gone and does not burn a `seq`.
- A decode failure is never filtered. Rules decide "interesting", then the change trigger decides "new". Clearing the Received log or starting a connection calls `filters.forget()`.
- Filter paths address `to_dict()`'s real shape (enum = member NAME, bitfield = nested dict). Nothing inside an array is addressable; `schema.filter_targets` never descends into arrays.
- Counters publish on a 2 Hz heartbeat. The per-row Hide (local mute) stays separate from server drops. See `gsim/docs/FILTERS.md` for usage.

### Frontend
- `FieldRenderer.jsx` is recursive and composes via `value` + `onChange(next)`, so form state is already the payload dict. Design tokens live only in `components/ui.jsx`.
- Three themes, each one `:root` block in `styles.css`: default navy (no `data-theme`), dark (`graphite`) and `light`. `index.html` repeats each ground colour for first paint. Any accent class at a colour step a block does not define silently falls through to Tailwind's value, so check contrast.
- Console auto-scroll keys on the newest entry's `seq`, never on `entries.length`, and the scroller sets `overflow-anchor: none`.
- `scalarError`/`countInvalid` (`lib/schema.js`) flag a bad number as it is typed and disable Send and Behaviour; unparseable text is held as `NaN`. The server still validates every payload.
- Growable arrays are capped by `maxArrayItems` (`lib/schema.js`) to what the sibling counter can hold. Compose drafts live in a ref `Map` in `App` so they survive remounts.
- `ContextMenu` dismisses by containment check, not capture-phase racing. Test UI actions with real `mousedown -> mouseup -> click`, not `element.click()`.

### Packaging (frozen app and MSI)
- UI preferences live in the window's `localStorage`, which is keyed by port: the desktop app needs its fixed `DESKTOP_PORT` and `paths.WEBVIEW_DIR` to keep them. A second window on a fallback port starts from defaults.
- `GSim.spec` `datas` and `gsim/paths.py` are one contract: every read-only directory under `BUNDLE_ROOT` must be copied at the same relative path. Edit them together.
- `core` ships as data as well as being imported (`bootstrap.py` checks `CORE_ROOT`; structures load from real `.py` files). Structures files are not shipped, seeded or owned by GSim.
- A windowed build has no `sys.stdout`/`sys.stderr`; `__main__._attach_streams` points them at `%LOCALAPPDATA%\GSim\logs\gsim.log`. Set `GSIM_BUILD_CONSOLE=1` for a console build.
- Program Files is read-only: when frozen, `CONFIGS_DIR` moves to `%LOCALAPPDATA%\GSim` and is seeded once and never overwritten (`paths.seed_user_data`).
- `gsim/__init__.py` `__version__` is the only version source (`major.minor.patch`; MSI ignores a fourth field).

## Code Style & Constraints

- Follow the root conventions. Beyond them: keep GSim stricter than core only in `api/models.py`.
- UI changes: do exactly what the user asked and nothing more. No unrequested buttons, fields, labels, tooltips, panels, styling, layout or behaviour changes. If something extra seems worth adding, ask the user first and add it only on a clear yes.
- Facts about `core` behaviour must be verified against real code; re-verify a stale claim against the real encoder before trusting a comment.
- Never add a second copy of `core`'s defaulting rules; call `fill()`.
- Keep route handlers that touch `core` as plain `def`.

## Reference Codebases

- Gateway boundary: `gsim/core_gateway/bootstrap.py`, `gsim/core_gateway/runtime.py`.
- Schema and payload logic: `gsim/core_gateway/schema.py`, `gsim/core_gateway/payloads.py`; client mirrors `gsim/web/src/lib/schema.js`, `gsim/web/src/lib/fieldTargets.js`.
- API contract: `gsim/api/models.py`, `gsim/api/routes/`, `gsim/api/app.py`.
- Behaviours and timing: `gsim/core_gateway/behaviours.py`, `eventgen/core_gateway/timing.py`, `gsim/core_gateway/delay.py`.
- Unit folders: `gsim/core_gateway/units.py`, `gsim/api/routes/units.py`, `gsim/tests/test_units.py`.
- Filters: `gsim/core_gateway/filters.py`, `gsim/docs/FILTERS.md`.
- UI primitives and form renderer: `gsim/web/src/components/ui.jsx`, `gsim/web/src/components/FieldRenderer.jsx`.
- Packaging: `GSim.spec`, `gsim/paths.py`, `installer/GSim.wxs`, `scripts/build_installer.ps1`.
