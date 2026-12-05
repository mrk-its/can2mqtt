"""FIRMWARE_MAP follows the firmware files: the version an install sends and the one Home Assistant is told (run:
pytest tests/)."""

import asyncio
import collections
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from awesomeversion import AwesomeVersion

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from can2mqtt import can2mqtt as c2m  # noqa: E402

NODE = 0x37
OLD = AwesomeVersion("2027.1.0.20261204.231033")  # built with ESPHome dev
NEW = AwesomeVersion("2026.12.0.20261204.234819")  # built later with an older ESPHome: a lower version


class RecordingUpdate:
    def __init__(self):
        self.published = []

    async def publish_version(self, mqtt_client, ver):
        self.published.append(ver)


@pytest.fixture(autouse=True)
def clean_maps(monkeypatch):
    monkeypatch.setattr(c2m, "FIRMWARE_MAP", type(c2m.FIRMWARE_MAP)(c2m.FIRMWARE_MAP.default_factory))
    monkeypatch.setattr(c2m, "FIRMWARE_FILES", collections.defaultdict(dict), raising=False)


def run(events):
    """Feeds the handler `events` (callables taking it) with node NODE registered; returns the published versions."""
    update = RecordingUpdate()
    network = {NODE: SimpleNamespace(update_entity=update)}

    async def main():
        handler = c2m.FirmwareHandler(network, mqtt_client=None)
        for event in events:
            event(handler)
        await asyncio.sleep(0)  # the publish tasks

    asyncio.run(main())
    return update.published


def test_rewritten_file_replaces_its_version_even_if_lower():
    """dimmer4, 2026-12-04: a newer build with a lower version string written over the same file kept the old version
    in FIRMWARE_MAP; the install sent the new file, the registration then announced the old version as an update."""
    published = run(
        [
            lambda h: h.on_new_firmware(Path("/config/dimmer4.bin"), NODE, OLD),
            lambda h: h.on_new_firmware("/config/dimmer4.bin", NODE, NEW),
        ]
    )
    assert c2m.FIRMWARE_MAP[NODE] == (NEW, "/config/dimmer4.bin")
    assert published == [OLD, NEW]


def test_highest_of_several_files_then_fallback_on_delete():
    published = run(
        [
            lambda h: h.on_new_firmware("/config/a.bin", NODE, NEW),
            lambda h: h.on_new_firmware("/config/b.bin", NODE, OLD),
            lambda h: h.on_delete_firmware("/config/b.bin"),
        ]
    )
    assert c2m.FIRMWARE_MAP[NODE] == (NEW, "/config/a.bin")
    assert published == [NEW, OLD, NEW]


def test_delete_of_a_file_found_at_startup():
    """The startup scan passes Path objects, inotify str: both name the same file."""
    published = run(
        [
            lambda h: h.on_new_firmware(Path("/config/dimmer4.bin"), NODE, OLD),
            lambda h: h.on_delete_firmware("/config/dimmer4.bin"),
        ]
    )
    assert NODE not in c2m.FIRMWARE_MAP
    assert NODE not in c2m.FIRMWARE_FILES
    assert published == [OLD, None]  # None: no update offered


def test_file_reused_for_another_node():
    other = 0x38
    run(
        [
            lambda h: h.on_new_firmware("/config/x.bin", NODE, OLD),
            lambda h: h.on_new_firmware("/config/x.bin", other, NEW),
        ]
    )
    assert NODE not in c2m.FIRMWARE_MAP
    assert c2m.FIRMWARE_MAP[other] == (NEW, "/config/x.bin")
