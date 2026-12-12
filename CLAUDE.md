# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

can2mqtt bridges ESPHome nodes running [esphome-canopen](https://github.com/mrk-its/esphome-canopen) (CANopen over
CAN) to MQTT with Home Assistant discovery. It ships as a Home Assistant add-on (`config.yaml`, `Dockerfile`, `run.sh`)
and as a standalone CLI.

## Commands

The venv lives in `venv/` (editable install; setup and recreating it: `docs/README.md#development-setup`).

```sh
./venv/bin/pip install -e '.[dev]'                       # install (deps come from git: canopen-asyncio, esp_usb_serial)
./venv/bin/python -m pytest tests                         # all tests (~1 min), python-can virtual bus, no hardware
./venv/bin/python -m pytest tests/test_registration.py -k republish   # one test
./venv/bin/black src tests                                # formatting (no other linter)
./venv/bin/can2mqtt -i socketcan -c can0 -s mqtt://user:password@localhost   # run
```

CI (`.github/workflows/test.yml`) runs pytest on Python 3.12 and test-builds the add-on image for amd64 / aarch64.

## Architecture

Read `docs/architecture.md` before changing the main loop, registration, MQTT topics or SDO handling; it is the
reference and should be kept in step with the code. `docs/parallel-registration.md` covers registration tasks and
heartbeat tracking.

- `start()` in `src/can2mqtt/can2mqtt.py` runs `mqtt_session()` (connects and reconnects to MQTT, runs
  `mqtt_reader()` per connection), `can_reader()` and `state_refresher()` under `asyncio.gather()`: an exception
  escaping any of them exits the process (an `MqttError` only ends the connection, `mqtt_session()` reconnects).
  Everything publishes through the `MqttConnection` wrapper, which drops messages while disconnected. Code reached
  from these loops (MQTT commands, the Home Assistant birth message) must catch SDO errors itself.
- **Node lifecycle:** nodes are discovered passively (`can_network.scanner.nodes`). `can_reader()` is a once-a-second
  supervisor: it creates the `RemoteNode`, attaches can2mqtt's own attributes to it (`is_initialized`,
  `register_task`, `availability`, …; table in `docs/architecture.md`), and starts a `registration_task()` for any
  node that is `OPERATIONAL` and not `is_initialized`, bounded by a semaphore. A failed registration leaves the node
  uninitialized, so the next pass retries; setting `is_initialized = False` is how a node gets registered again. A
  boot-up heartbeat calls `reload_node()`.
- **Registration** (`register_node()` → `process_node()`) reads the node's object dictionary over SDO, creates
  entities via `EntityRegistry.create()` (type id from the node's EntityTypes array), publishes discovery configs,
  waits `HA_DISCOVERY_DELAY` (states aren't retained, Home Assistant must subscribe first), publishes initial states,
  then attaches TPDO callbacks that turn PDOs into MQTT state messages.
- **Entities** (`entities.py`): classes registered per `(type_id, version)`; `StateMixin` / `CommandMixin` map
  `can_state_XXX_KKKKKKKK` / `can_cmd_XXX_KKKKKKKK` topics to OD keys (`index << 16 | subindex << 8`). Built-in
  entities (`BUILTIN = True`: NMT state, update, NMT buttons, log level select) are created by can2mqtt, not listed
  by the node.
- **Module-level state:** `Entity._entities` (all entities, keyed by unique id), `FIRMWARE_MAP` (node id → firmware
  version / path from `firmware_scanner.py`), `watchdog_timer`, `remote_log_mode`. Tests reset or monkeypatch these.
- **Firmware OTA:** `program_download.py` (CiA 302-3, the esphome-canopen hub) or `legacy_upload()` (OD 0x3000) in
  `can2mqtt.py`. `firmware_scanner.py` watches the firmware directory with inotify.
- **Remote logs:** `remote_logs.py` reads ESPHome logs from OD 0x3100 in a per-node background task.

### SDO rules

- canopen-asyncio (a fork of python-canopen with `aget_raw()`, `aupload()`, `tpdo.aread()`, …) runs each transfer in
  a worker thread under `node.sdo.lock`. **Never cancel a task that is inside an SDO transfer**: the lock is released
  while the thread keeps using the channel. Stop work with a flag checked between transfers (`remote_logs.stop()`,
  `reload_count`).
- `SdoAbortedError` and `SdoCommunicationError` are siblings (both `SdoError`); an SDO timeout can surface as
  `SdoAbortedError` code `0x05040000`, so catch both.

## Tests

- `tests/fake_node.py` / `tests/fake_ota_node.py` are fake esphome-canopen nodes on a python-can `virtual` bus;
  end-to-end tests connect a `canopen.Network` to a uuid-named virtual channel and drive `can_reader()` with heartbeat
  frames (`0x700 + id`, data `[5]` = OPERATIONAL).
- Unit tests use `SimpleNamespace` nodes (`fake_node()` in `test_registration.py`) with the attributes
  `can_reader()` adds: add new node attributes there too.

## Workflow

- Work on feature branches, PRs go into `dev` (not `main`, which is the stable add-on branch and lags behind).
  `dev` is the GitHub default branch: `Fixes #N` in a commit closes the issue as soon as it lands on `dev`.
- Every user-visible change gets an entry in `CHANGELOG.md` under `# vX.Y.Z - unreleased` on `dev`.
- Releases: `scripts/release.sh <version>` on `dev` (`0.2.13-b9` beta, `0.2.13` stable). The `Publish` workflow sets
  `config.yaml`'s `version` after the images are pushed; don't commit version bumps by hand
  (`docs/specs/releases.md`). `pyproject.toml`'s version is stale and unused.
- Unrelated problems noticed while working on something else (a warning in the test run, a small bug next to the
  code being changed) stay out of the current change. Propose a GitHub issue for each instead: show the title, the
  body (what is wrong, where as `path:line`, how it shows up, the proposed fix as a diff or code snippet) and the
  labels, and create it with `gh issue create` only after the user agrees. Label by what kind of issue it is: `bug`
  (wrong behaviour), `maintenance` (no visible change: warnings, deprecations, cleanup, refactoring) or
  `enhancement` (new or better behaviour), plus `good first issue` when the fix is a few obvious lines. If
  `maintenance` doesn't exist yet, propose creating it too
  (`gh label create maintenance --color c5def5 --description "Warnings, deprecations, cleanup; no visible change"`).
- The add-on passes its options to the CLI in `run.sh`; a new CLI option that should be configurable in the add-on
  needs `config.yaml` (`options` / `schema`) and `run.sh` changes too.
