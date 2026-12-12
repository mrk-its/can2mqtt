# v0.2.13 - 2026-12-12
- fix can2mqtt exiting when the MQTT connection is refused (e.g. while Home Assistant's Mosquitto starts) or
  lost: it connects again (after 2 s, growing to every 10 s) and then republishes discovery configs, states and
  availability. The CAN side keeps running meanwhile: nodes aren't registered again (#17)
- fix nodes that are offline announced `online` (and their states read, each timing out) after a Home
  Assistant restart
- new option `state_refresh_interval` / `--state-refresh-interval N` (add-on: 300 s by default, CLI: off):
  re-read all entity states about every `N` seconds, one node at a time, so Home Assistant catches up with
  state changes whose CAN messages were lost, e.g. while a network CAN gateway restarted (#23)
- fix the add-on not starting with `interface: udp_multicast` ("msgpack not installed"): can2mqtt now depends on
  `python-can[multicast]`, which installs `msgpack` (#22)
- fix can2mqtt exiting when a node didn't answer SDO while states were republished after a Home Assistant
  restart: the node is skipped and registered again, the other nodes go on. An SDO abort during registration is
  logged as a warning instead of an "unknown exception" traceback (#21)
- releases: one `scripts/release.sh` run publishes a release; Home Assistant offers a version only after its images
  are on Docker Hub, and tests run before every release. The image is built with the new Home Assistant build
  actions on the `ghcr.io/home-assistant/base:3.23` base image. The add-on no longer lists `i386`, which never had an
  image
- fix the firmware offered for a node after its file was replaced by a build with a lower version (e.g. built with an
  older ESPHome): the old version stayed known for the file, the install sent the new one and Home Assistant then
  offered the old version as an update. Also: a deleted firmware file is forgotten (an install no longer tries it),
  also for files found at startup
- fix the update entity staying "in progress" at 100 % in Home Assistant after a failed firmware
  upload (until the node registered again): a failed upload now publishes `in_progress: false`
- fix the MQTT password (`-s mqtt://user:password@host`) logged in clear text at startup, by
  can2mqtt and by the add-on's `run.sh` command line echo (#19)
- numbers: Home Assistant gets the number's own `min` / `max` / `step` (metadata `0x09..0x0B` of
  esphome-canopen `canopen_entities`; nodes without them: the range of a scaled encoding). The
  encoding range (`0x07` / `0x08`) is no longer sent as `min_value` / `max_value`, which Home
  Assistant ignored (numbers showed 0..100)
- fix commands of scaled numbers (`size: 1` / `2`) written to the node unscaled: a number with
  `min_value: 0`, `max_value: 720` set to 360 got 360 on the wire, which the node read as ~4
- **Restart** button for every node (sends the CANopen NMT "reset node" command, the node reboots
  and is registered again); **NMT Start / Stop / Pre-operational** buttons, disabled by default
- `node_cmd_XXX/nmt` topic: accepts command names (`RESET`, `pre_operational`, …) and hex numbers
  (`0x81`)
- fix an invalid payload on `node_cmd_XXX/nmt` stopping can2mqtt
- remote logs: node log lines below INFO (debug / verbose) are shown at INFO, without
  `--log-level DEBUG`
- remote logs: fix Log Data transfers aborted with SDO abort 0x05040004 (CRC error) on CANopenNode
  based nodes
- docs: development setup (local virtualenv) in `docs/README.md`
- **Remote log level** select for every node with remote logs: choose the level in Home Assistant,
  `OFF` stops reading; the choice survives node reboots (restart the node to see its boot logs) until
  can2mqtt restarts. Also `node_cmd_XXX/log_level`
- **remote logs are no longer read by default**: `remote_log_level` / `--remote-log-level` defaults
  to `NONE` (was `AUTO`); set `AUTO` for the old behaviour
- firmware update on the CiA 302-3 program download objects (`0x1F50`, `0x1F51`, `0x1F56`,
  `0x1F57`, `ota: - platform: canopen` of the esphome-canopen hub), chosen per node at registration;
  the `0x3000` objects keep working for all other nodes. The node reports a CRC-32 of the received
  image, checked before it is started
- fix `node_cmd_XXX/firmware` passing the compression flag as the MQTT client

# v0.2.12 - 2026-10-26
- faster startup: read the TPDO configuration during the pause before publishing initial
  states instead of waiting idle

# v0.2.11 - 2026-10-26
- faster startup: nodes are registered in parallel (83s → 23s for 18 nodes); new option
  `--max-parallel-registrations` (default 4, add-on: via `extra_args`)
- fix nodes reported offline for up to a minute right after registration
- developer documentation in `docs/`

# v0.2.10 - 2026-10-25
- remote ESPHome logs over CANopen (esphome-canopen `remote_logs:`, OD 0x3100),
  forwarded as `node.<name>` loggers; new add-on option `remote_log_level`
- remote logs: use the block size advertised by the node (0x3100:7)
- remote logs: stop the log reader without cancelling its SDO transfer
- docs: CAN OTA of Zephyr/MCUboot nodes (use the signed image)

# v0.2.9 - 2025-12-08
- re-publish availability topics after node refresh
- show node ids in hex

# v0.2.8 - 2025-07-06
- rebuild with last canopen-asyncio (fixes update progress bar)

# v0.2.7 - 2025-05-30
- CAN OTA: show progress bar
- add pyasyncore to deps

# v0.2.6 - 2025-05-04
- CAN OTA: compress firmware only if device supports compression
- fix Update entity

# v0.2.5 - 2025-02-23
- CAN OTA (firmware updates via CAN) bugfixes

# v0.2.4 - 2025-02-02
- support more TPDO mapping entries

# v0.2.3 - 2025-01-02
- suport for esphome-canopen rev1:
  * LightV1 with optional brightness / color temp support
  * CoverV1 with optional position / tilt

# v0.2.2 - 2024-12-29
- cleanup EDS files
- human-readable entity ids
- lights: better color temp handling
- covers: use scaling utils

# v0.2.1-b1 - 2024-11-25
- rename esphome-canbus-proxy to esphome-canbus-usb-serial

# v0.2.0 - 2024-11-04
- up to 64 entities in esphome.eds
- set sdo variables synchronously
- use object_directory.add_object
- cleanup logging
- fix firmware version regex
- BUGFIX: do not share OD between nodes!
- add CAN heartbeat watchdog
- pass extra args to can2mqtt
- install esp_can with esptool
- set watchdog-timeout to 60 seconds
- fix interface_opts_json handling
- OTA: don't set node to pre-operational
- tmp: don't disable upload button while uploading
- get rid of mqtt_can
- declare metadata properties as OCTET_STRINGS, fixes #20

# [v0.1.9.1](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9.1) - 2024-10-20

- update entity: do not show install when can ota is not enabled
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.9...v0.1.9.1

[Changes][v0.1.9.1]


<a id="v0.1.9"></a>
# [v0.1.9](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9) - 2024-10-19

**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.8...v0.1.9

[Changes][v0.1.9]


<a id="v0.1.9-b7"></a>
# [v0.1.9-b7](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9-b7) - 2024-10-19

- update entity: implement update command
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b6...v0.1.9-b7

[Changes][v0.1.9-b7]


<a id="v0.1.9-b6"></a>
# [v0.1.9-b6](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9-b6) - 2024-10-19

- bugfixes
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b5...v0.1.9-b6

[Changes][v0.1.9-b6]


<a id="v0.1.9-b5"></a>
# [v0.1.9-b5](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9-b5) - 2024-10-19

* initial support for update entity
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b4...v0.1.9-b5

[Changes][v0.1.9-b5]


<a id="v0.1.9-b4"></a>
# [v0.1.9-b4](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9-b4) - 2024-10-15

* enable host_network
* enable NET_ADMIN priviledge
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b3...v0.1.9-b4

[Changes][v0.1.9-b4]


<a id="v0.1.9-b3"></a>
# [v0.1.9-b3](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9-b3) - 2024-10-15

* bugfix
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b2...v0.1.9-b3

[Changes][v0.1.9-b3]


<a id="v0.1.9-b2"></a>
# [v0.1.9-b2](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9-b2) - 2024-10-15

* bugfix
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b1...v0.1.9-b2

[Changes][v0.1.9-b2]


<a id="v0.1.9-b1"></a>
# [v0.1.9-b1](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.9-b1) - 2024-10-15

* fix github 'publish' action
**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.8...v0.1.9-b1

[Changes][v0.1.9-b1]


<a id="v0.1.8"></a>
# [v0.1.8](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.8) - 2024-10-15

* initial support for alarm_control_panel

**Full Changelog**: https://github.com/mrk-its/can2mqtt/compare/v0.1.8-b1...v0.1.8

[Changes][v0.1.8]


<a id="v0.1.8-b1"></a>
# [0.1.8-b1 (v0.1.8-b1)](https://github.com/mrk-its/can2mqtt/releases/tag/v0.1.8-b1) - 2024-09-22

**Full Changelog**: https://github.com/mrk-its/can2mqtt/commits/v0.1.8-b1

[Changes][v0.1.8-b1]


[v0.1.9.1]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9...v0.1.9.1
[v0.1.9]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b7...v0.1.9
[v0.1.9-b7]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b6...v0.1.9-b7
[v0.1.9-b6]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b5...v0.1.9-b6
[v0.1.9-b5]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b4...v0.1.9-b5
[v0.1.9-b4]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b3...v0.1.9-b4
[v0.1.9-b3]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b2...v0.1.9-b3
[v0.1.9-b2]: https://github.com/mrk-its/can2mqtt/compare/v0.1.9-b1...v0.1.9-b2
[v0.1.9-b1]: https://github.com/mrk-its/can2mqtt/compare/v0.1.8...v0.1.9-b1
[v0.1.8]: https://github.com/mrk-its/can2mqtt/compare/v0.1.8-b1...v0.1.8
[v0.1.8-b1]: https://github.com/mrk-its/can2mqtt/tree/v0.1.8-b1

<!-- Generated by https://github.com/rhysd/changelog-from-release v3.8.0 -->
