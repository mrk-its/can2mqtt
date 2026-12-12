import asyncio
import hashlib
from collections import defaultdict
import logging
import json
import os
import re
import time
import zlib

import aiomqtt
import canopen

from canopen.network import Network
from canopen.node import RemoteNode
from canopen.nmt import NMT_COMMANDS

from canopen.sdo.exceptions import SdoAbortedError, SdoCommunicationError
from canopen.objectdictionary import (
    import_od,
    datatypes,
    ODRecord,
    ODArray,
    ODVariable,
)

from . import program_download
from .utils import parse_mqtt_server_url, redact_auth
from .entities import (
    EntityRegistry,
    StateMixin,
    CommandMixin,
    Entity,
    NMTButton,
    NMT_BUTTONS,
    RemoteLogLevelSelect,
)
from . import firmware_scanner
from . import remote_logs

from .firmware_scanner import cleanup_version

CODE_SUBINDEX_NOT_FOUND = 0x06090011
CODE_OBJECT_NOT_FOUND = 0x06020000

ESPHOME_VENDOR_ID = 0xA59A08F5
ESPHOME_PRODUCT_CODE = 0x6BDFA1D9

logger = logging.getLogger("can2mqtt.entities")


TOPIC_RE = re.compile(r"([\w-]+)/can_([0-9a-fA-F]{1,7})/(.*)")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# node id -> (version, path) of the firmware an install sends: the highest version among FIRMWARE_FILES[node id]
FIRMWARE_MAP = defaultdict(lambda: (None, None))
# node id -> {path: version} of every firmware file in the firmware directory (paths as str)
FIRMWARE_FILES = defaultdict(dict)


WATCHDOG_TIMEOUT_EXIT_CODE = 42

# min. time between publishing a node's discovery configs and its initial states
HA_DISCOVERY_DELAY = 1.0

# delay before reconnecting to the MQTT broker: doubled after each failed attempt, up to the max
MQTT_RECONNECT_DELAY = 2.0
MQTT_RECONNECT_MAX_DELAY = 10.0


class MqttConnection:
    """Stands for the MQTT client for the whole process (callbacks keep a reference to it) and forwards
    to the client of the current connection, see mqtt_session(). While disconnected, publishing drops
    the message instead of raising: nothing is retained, everything is republished after the next
    connect. subscribe() / messages() are used inside a connection only."""

    def __init__(self):
        self.client = None

    @property
    def connected(self):
        return self.client is not None

    async def publish(self, topic, payload=None, *args, **kwargs):
        client = self.client
        if client is None:
            logger.debug("MQTT disconnected, not published: %s", topic)
            return
        try:
            await client.publish(topic, payload, *args, **kwargs)
        except aiomqtt.MqttError as e:
            logger.debug("MQTT publish of %s failed: %s", topic, e)

    async def subscribe(self, *args, **kwargs):
        return await self.client.subscribe(*args, **kwargs)

    def messages(self, *args, **kwargs):
        return self.client.messages(*args, **kwargs)


class QuitException(Exception):
    def __init__(self, descr, exit_code=127):
        super().__init__(descr)
        self.exit_code = exit_code


async def async_try_iter_items(obj):
    try:
        async for key in obj:
            if not key:
                continue
            logger.debug("trying to read %s", key)
            try:
                val = await obj[key].aget_raw()
                logger.debug("val: %s", val)
                yield key, val
            except SdoAbortedError as e:
                if e.code == CODE_SUBINDEX_NOT_FOUND:
                    logger.debug("subindex not found")
                    continue
                logger.info("error: %08x", e.code)
                raise
    except SdoAbortedError as e:
        if e.code != CODE_OBJECT_NOT_FOUND:
            raise


class WatchdogTimer:
    _time = 0

    def __init__(self, timeout):
        self._timeout = timeout
        self.reset()

    def reset(self):
        self._time = time.time()

    def passed(self):
        return time.time() - self._time >= self._timeout


watchdog_timer = None
remote_log_mode = "NONE"  # --remote-log-level, until a level is chosen with the node's log level select


def reload_node(node):
    logger.info("reloading node %02x", node.id)
    node.is_initialized = False
    # a registration in progress isn't cancelled (see remote_logs.stop), registration_task()
    # notices the reload and the node is registered again
    node.reload_count += 1
    remote_logs.stop(node)
    for _, map in node.tpdo.map.items():
        map.clear()
        map.callbacks.clear()  # probably above clear should do that??


def get_heartbeat_cb(mqtt_client, node):
    def on_heartbeat(status):
        watchdog_timer.reset()
        logger.debug("heartbeat from %02x: %s", node.id, status)
        if status == 0:
            reload_node(node)
        node.last_heartbeat_time = time.time()
        if node.ntm_state_entity:
            state_topic = node.ntm_state_entity.get_state_topic()
            asyncio.create_task(
                mqtt_client.publish(state_topic, payload=str(status), retain=False)
            )

    return on_heartbeat


def get_tptd_cb(mqtt_client):
    async def on_tptd(map):
        node_id = map.pdo_node.node.id
        for v in map.map:
            key = (v.index << 16) | (v.subindex << 8)
            entity = StateMixin.get_entity_by_node_state_key(node_id, key)
            if entity:
                try:
                    state_topic, value = entity.get_mqtt_state(key, await v.aget_raw())
                    await mqtt_client.publish(state_topic, payload=value, retain=False)
                    logger.debug(
                        "MQTT publish topic: %s value: %s - ok", state_topic, value
                    )
                except ValueError as e:
                    logger.error("%s", e)
            else:
                logger.warning("no entity for node: %d, key: %08x", node_id, key)

    return on_tptd


def od_variable(_type, name, index, subindex, default=None):
    var = ODVariable(name, index, subindex)
    var.data_type = _type
    if default is not None:
        var.default = default
    return var


async def process_node(
    mqtt_client, mqtt_topic_prefix: str, node: RemoteNode, revision: int
):
    try:
        node.sw_version = cleanup_version(await node.sdo["SoftwareVersion"].aget_raw())
    except SdoAbortedError as e:
        node.sw_version = None

    # TODO - implement node caching using (node.id, sw_version) as a key

    node.device_name = await node.sdo["DeviceName"].aget_raw()

    try:
        node.hw_version = await node.sdo["HardwareVersion"].aget_raw()
    except SdoAbortedError as e:
        pass

    try:
        node.prod_heartbeat_time = await node.sdo["ProducerHeartbeatTime"].aget_raw()
    except SdoAbortedError as e:
        pass

    props = [
        ("node_id", f"{node.id:02x}"),
        ("device name", node.device_name),
        ("heartbeat time (ms)", node.prod_heartbeat_time),
    ]
    if node.sw_version:
        props.append(("ver", node.sw_version))

    logger.info(", ".join(f"{k}: {v}" for k, v in props))

    entity = EntityRegistry.create(0, node, 0, mqtt_topic_prefix=mqtt_topic_prefix)
    node.ntm_state_entity = entity
    entity.set_property("name", "NMT State")
    await entity.publish_config(mqtt_client)
    logger.info("  entity: %r", entity)

    # hub OTA (CiA 302-3 objects), or the 0x3000 objects of canopen_entities and the old component
    node.program_download = await program_download.supported(node)
    supports_firmware_update = node.program_download
    firmware_flags = 0  # the hub OTA takes no compressed images
    if not node.program_download:
        firmware_flags = 1  # firmware compression is enabled by default
        try:
            supports_firmware_update = bool(
                await node.sdo["Firmware"]["Firmware Max Index"].aget_raw()
            )
            if supports_firmware_update:
                firmware_flags = await node.sdo["Firmware"]["Firmware Flags"].aget_raw()
        except SdoAbortedError as e:
            pass
    logger.info(
        "node %02x: firmware update: %s",
        node.id,
        "CiA 302-3"
        if node.program_download
        else ("0x3000" if supports_firmware_update else "none"),
    )

    update_entity = EntityRegistry.create(
        255, node, 255, mqtt_topic_prefix=mqtt_topic_prefix
    )
    update_entity.disable_upload = not supports_firmware_update
    update_entity.flags = firmware_flags

    await update_entity.publish_config(mqtt_client)
    logger.info("  entity: %r", update_entity)
    node.update_entity = update_entity

    for key in NMT_BUTTONS:
        button = NMTButton(node, key, mqtt_topic_prefix)
        await button.publish_config(mqtt_client)
        logger.info("  entity: %r", button)

    await setup_remote_logs(mqtt_client, mqtt_topic_prefix, node)

    if revision == 0:
        entity_types_index = 0x2000
        data_type = datatypes.UNSIGNED8
    elif revision == 1:
        entity_types_index = 0x2001
        data_type = datatypes.UNSIGNED32
    else:
        logger.warning("node revision: %d is not supported")
        return

    entity_types_index = 0x2000 if revision == 0 else 0x2001

    entity_types = ODArray("EntityTypes", entity_types_index)
    entity_types.add_member(
        od_variable(datatypes.UNSIGNED8, "EntityTypes_len", entity_types_index, 0)
    )
    entity_types.add_member(
        od_variable(data_type, "EntityTypes_item1", entity_types_index, 1)
    )
    node.object_dictionary.add_object(entity_types)

    node_entity_ids = set()

    async for entity_index, entity_type in async_try_iter_items(
        node.sdo["EntityTypes"]
    ):
        try:
            entity = EntityRegistry.create(
                entity_type,
                node,
                entity_index,
                mqtt_topic_prefix=mqtt_topic_prefix,
            )
            node_entity_ids.add(entity.unique_id)
            logger.info("  entity: %r", entity)
        except KeyError:
            logger.warning(
                "  Unknown entity type: %d, index: %d",
                entity_type,
                entity_index,
            )
            continue

        base_index = 0x2000 + entity_index * 16
        node.object_dictionary.add_object(ODRecord("states", base_index + 1))
        node.object_dictionary.add_object(ODRecord("cmds", base_index + 2))

        entity.setup_object_dictionary(node, base_index)

        async for key, value in async_try_iter_items(node.sdo[base_index]):
            entity.set_metadata_property(key, value)

        await entity.publish_config(mqtt_client)

    # states aren't retained: give Home Assistant time to process the configs and subscribe to
    # the state topics before the initial states, read the TPDO configuration meanwhile
    configs_published = time.monotonic()

    for _, map in node.tpdo.map.items():
        map.clear()
        map.callbacks.clear()  # probably above clear should do that??

    await node.tpdo.aread()

    await asyncio.sleep(
        max(0.0, HA_DISCOVERY_DELAY - (time.monotonic() - configs_published))
    )
    for entity in Entity.entities():
        if entity.BUILTIN:
            continue  # NMT State, Update, NMT buttons: not listed in EntityTypes
        if entity.node.id == node.id:
            if entity.unique_id in node_entity_ids:
                await entity.mqtt_initial_publish(mqtt_client)
            else:
                await entity.remove_config(mqtt_client)
                Entity.remove_entity(entity.unique_id)

    # PDOs are published only after the initial states
    on_tptd = get_tptd_cb(mqtt_client)
    for _, map in node.tpdo.map.items():
        map.add_callback(on_tptd)

    if node.update_entity:
        rev, _ = FIRMWARE_MAP[node.id]
        await node.update_entity.publish_version(mqtt_client, rev)
    if node.log_level_entity:
        await node.log_level_entity.publish_state(mqtt_client)


async def setup_remote_logs(mqtt_client, mqtt_topic_prefix, node):
    """Subscribe to the node's remote logs at the level chosen with its log level select (kept across node
    reboots), else --remote-log-level; publish the select for nodes with remote logs."""
    mode = node.remote_log_level or remote_log_mode
    try:
        level = await remote_logs.setup(node, mode)
    except SdoCommunicationError as e:
        logger.warning("node %02x: remote logs setup failed: %r", node.id, e)
        return
    if level is not None:
        node.log_level_entity = RemoteLogLevelSelect(node, mqtt_topic_prefix)
        await node.log_level_entity.publish_config(mqtt_client)
        logger.info("  entity: %r", node.log_level_entity)
    elif node.log_level_entity:  # new firmware without remote_logs:
        await node.log_level_entity.remove_config(mqtt_client)
        Entity.remove_entity(node.log_level_entity.unique_id)
        node.log_level_entity = None


async def change_remote_log_level(mqtt_client, node, name):
    """The node's log level select: subscribe at the new level now (NONE switches the node's logging off)."""
    node.remote_log_level = name
    logger.info("node %02x: remote log level %s", node.id, name)
    try:
        await remote_logs.setup(node, name, turn_off=True)
    except (SdoAbortedError, SdoCommunicationError) as e:
        # applied at the next registration
        logger.warning("node %02x: remote log level change failed: %r", node.id, e)
    if node.log_level_entity:
        await node.log_level_entity.publish_state(mqtt_client)


async def register_node(
    mqtt_client, mqtt_topic_prefix: str, can_network: Network, node: RemoteNode
):
    try:
        vendor_id = await node.sdo["Identity"]["VendorId"].aget_raw()
        product_code = await node.sdo["Identity"]["ProductCode"].aget_raw()
        revision = await node.sdo["Identity"]["RevisionNumber"].aget_raw()
    except SdoAbortedError as e:
        logger.warning("node: %02x can't read identity info, skipping", node.id)
        return

    node.is_supported = (
        vendor_id == ESPHOME_VENDOR_ID and product_code == ESPHOME_PRODUCT_CODE
    )

    if not node.is_supported:
        logger.warning(
            "node %02x: vendor: %s, product: %s is not supported, skipping",
            node.id,
            vendor_id,
            product_code,
        )
        node.is_initialized = True
        return

    logger.info("RevisionNumber: %08x", revision)

    await process_node(mqtt_client, mqtt_topic_prefix, node, revision)

    node.is_initialized = True


async def registration_task(
    mqtt_client,
    mqtt_topic_prefix: str,
    can_network: Network,
    node: RemoteNode,
    semaphore: asyncio.Semaphore,
):
    try:
        async with semaphore:
            reload_count = node.reload_count
            logger.info("registering node: %02x", node.id)
            await register_node(mqtt_client, mqtt_topic_prefix, can_network, node)
            if node.reload_count != reload_count:
                logger.info(
                    "node %02x rebooted during registration, registering again",
                    node.id,
                )
                node.is_initialized = False
            elif node.is_initialized and node.is_supported:
                await publish_node_availability(
                    mqtt_client, mqtt_topic_prefix, node, force=True
                )
    except (SdoAbortedError, SdoCommunicationError) as e:
        logger.warning("node: %02x: %r", node.id, e)
    except Exception:
        logger.exception("node: %02x: unknown exception", node.id)
    finally:
        node.register_task = None


async def publish_node_availability(
    mqtt_client, mqtt_topic_prefix: str, node: RemoteNode, force=False
):
    is_online = not node.prod_heartbeat_time or (
        (time.time() - node.last_heartbeat_time) < 2 * node.prod_heartbeat_time / 1000.0
    )
    availability = "online" if is_online else "offline"
    if node.availability != availability or force:
        logger.info("node %02x is %s", node.id, availability)
        node.availability = availability
        await mqtt_client.publish(node.availability_topic, payload=node.availability)
        await publish_can2mqtt_status(mqtt_client, mqtt_topic_prefix, "online")


def setup_common_od(od):
    for tpdo_index in range(8):
        tpdo_params = ODRecord(f"TPDO{tpdo_index}_params", 0x1800 + tpdo_index)
        tpdo_params.add_member(
            od_variable(
                datatypes.UNSIGNED8,
                f"TPDO{tpdo_index}_params_len",
                0x1800 + tpdo_index,
                0,
                default=2,
            )
        )
        tpdo_params.add_member(
            od_variable(
                datatypes.UNSIGNED32, f"TPDO{tpdo_index}_cob_id", 0x1800 + tpdo_index, 1
            )
        )
        tpdo_params.add_member(
            od_variable(
                datatypes.UNSIGNED8,
                f"TPDO{tpdo_index}_transmission_type",
                0x1800 + tpdo_index,
                2,
            )
        )
        od.add_object(tpdo_params)

        tpdo_mappings = ODRecord(f"TPDO{tpdo_index}_mappings", 0x1A00 + tpdo_index)
        tpdo_mappings.add_member(
            od_variable(
                datatypes.UNSIGNED8,
                f"TPDO{tpdo_index}_mappings_len",
                0x1A00 + tpdo_index,
                0,
                default=64,
            )
        )
        for subidx in range(64):
            tpdo_mappings.add_member(
                od_variable(
                    datatypes.UNSIGNED32,
                    f"TPDO{tpdo_index}_mappings_item{subidx + 1}",
                    0x1A00 + tpdo_index,
                    subidx + 1,
                )
            )
        od.add_object(tpdo_mappings)


async def can_reader(
    can_network,
    mqtt_client,
    mqtt_topic_prefix,
    semaphore,
    sdo_response_timeout=None,
    sdo_max_retries=None,
):
    watchdog_timer.reset()
    await publish_can2mqtt_status(mqtt_client, mqtt_topic_prefix, "online")

    while True:
        for node_id in can_network.scanner.nodes:
            node = can_network.get(node_id)
            if not node:
                od = import_od(os.path.join(BASE_DIR, "eds/esphome.eds"))
                setup_common_od(od)
                node = can_network.add_node(node_id, od)
                if sdo_response_timeout is not None:
                    node.sdo.RESPONSE_TIMEOUT = sdo_response_timeout
                if sdo_max_retries is not None:
                    node.sdo.MAX_RETRIES = sdo_max_retries

                node.is_initialized = (
                    False  # basic initialization was done, reset on node reboot
                )
                node.is_supported = False  # it is ESPHome node

                node.last_heartbeat_time = time.time()
                node.availability = None
                node.availability_topic = (
                    f"{mqtt_topic_prefix}/can_{node_id:03x}/availability"
                )
                node.prod_heartbeat_time = None
                node.sw_version = None
                node.hw_version = None
                node.device_name = None
                node.ntm_state_entity = None
                node.log_task = None
                node.log_stop = None
                # remote logs: the level subscribed to (remote_logs.setup()), the log level
                # select, the level chosen with it (kept across node reboots)
                node.log_level = None
                node.log_level_entity = None
                node.remote_log_level = None
                node.firmware_upload_running = False
                node.program_download = False  # set at registration
                node.register_task = None  # running registration_task()
                node.reload_count = 0  # bumped by reload_node()

                # tracks heartbeats (availability, reload on reboot) before the node is registered
                node.nmt.add_hearbeat_callback(get_heartbeat_cb(mqtt_client, node))

            if (
                not node.is_initialized
                and node.register_task is None
                and node.nmt.state == "OPERATIONAL"
            ):
                node.register_task = asyncio.create_task(
                    registration_task(
                        mqtt_client, mqtt_topic_prefix, can_network, node, semaphore
                    )
                )

            if node.is_supported and node.register_task is None:
                await publish_node_availability(mqtt_client, mqtt_topic_prefix, node)
        await asyncio.sleep(1.0)

        if watchdog_timer.passed():
            raise QuitException("watchdog timeout", WATCHDOG_TIMEOUT_EXIT_CODE)


async def legacy_upload(node, payload, compress):
    """OD 0x3000 (canopen_entities and the old component). Returns what was sent: compressed if asked to."""
    firmware = node.sdo["Firmware"]
    await firmware["Firmware Size"].aset_raw(len(payload))
    await firmware["Firmware MD5"].aset_raw(hashlib.md5(payload).digest())
    logger.info("writing Firmware Data (block transfer), compression: %s", compress)
    if compress:
        compressed = zlib.compress(payload)
        logger.info("firmware size: %d, compressed: %d", len(payload), len(compressed))
        payload = compressed
    else:
        logger.info("firmware size: %d", len(payload))
    await firmware["Firmware Data"].aset_data(payload, block_transfer=True)
    return payload


async def firmware_upload(
    can_network: Network, node_id: int, payload, mqtt_client=None, compress=False
):
    node: RemoteNode = can_network.get(node_id)
    if not node:
        logger.warning("node %d doesn't exist", node_id)
        return
    node.firmware_upload_running = True  # pauses the remote log reader
    uploaded = False
    try:
        logger.info("Upload of %d bytes to node %d started", len(payload), node_id)
        t = time.time()
        event_loop = asyncio.get_event_loop()

        def progress_cb(pos, size):
            try:
                event_loop.create_task(
                    node.update_entity.publish_progress(mqtt_client, pos, size)
                )
            except Exception as e:
                print(e)

        node.sdo.progress_cb = progress_cb
        if getattr(node, "program_download", False):
            await program_download.upload(node, payload)
        else:
            payload = await legacy_upload(node, payload, compress)
        uploaded = True
        dt = time.time() - t
        logger.info(
            "Successfuly uploaded %d bytes to node %d, (%.1f seconds, %.0f bytes/sec)",
            len(payload),
            node_id,
            dt,
            len(payload) / dt,
        )
    except Exception as e:
        logger.exception("firmware update error: %s", e)
    finally:
        node.firmware_upload_running = False
        if mqtt_client:
            node.update_entity.disable_upload = False
            await node.update_entity.publish_config(mqtt_client)
            if not uploaded:
                # on success the node reboots and its registration publishes the versions
                rev, _ = FIRMWARE_MAP.get(node_id, (None, None))
                await node.update_entity.publish_upload_failed(mqtt_client, rev)


def parse_nmt_command(payload: bytes) -> int:
    """NMT command from an MQTT payload: a number ("129", "0x81") or a name ("RESET",
    "pre_operational", see canopen.nmt.NMT_COMMANDS)."""
    value = payload.decode("utf-8").strip()
    name = value.upper()
    for key in (name, name.replace("_", " "), name.replace("_", "-")):
        if key in NMT_COMMANDS:
            return NMT_COMMANDS[key]
    cmd = int(value, 0)
    if not 0 <= cmd <= 0xFF:
        raise ValueError(f"nmt command out of range: {cmd}")
    return cmd


def send_nmt_command(can_network, node_id: int, cmd: int):
    """Send an NMT command, node_id 0 = all nodes."""
    node = can_network.get(node_id) if node_id else None
    if node and getattr(node, "firmware_upload_running", False):
        logger.warning(
            "node %02x: nmt command 0x%02x during firmware upload", node_id, cmd
        )
    logger.info("sending nmt command 0x%02x to node %02x", cmd, node_id)
    if node:
        # also updates node.nmt.state (e.g. INITIALISING after a reset) until the next heartbeat
        node.nmt.send_command(cmd)
    else:
        can_network.send_message(0, [cmd, node_id])


# references to fire-and-forget tasks, so they aren't garbage collected
background_tasks = set()


async def republish_states(mqtt_client, can_network):
    """After a Home Assistant restart or an MQTT reconnect: publish every entity's state and the nodes'
    availability. An offline node isn't read (each read would time out) and stays offline. A node that
    doesn't answer SDO is logged and skipped (its other entities too, each would time out again), isn't
    announced online and is registered again by can_reader(); the others go on."""
    failed = set()
    for entity in Entity.entities():
        if entity.node.id in failed or entity.node.availability == "offline":
            continue
        try:
            await entity.mqtt_initial_publish(mqtt_client)
        except (SdoAbortedError, SdoCommunicationError) as e:
            logger.warning(
                "node %02x: can't read state of %r, skipping the node: %r",
                entity.node.id,
                entity,
                e,
            )
            failed.add(entity.node.id)
            # can_reader() registers it again (retried until it answers), which publishes its states
            # and availability
            entity.node.is_initialized = False
    for node_id in can_network.scanner.nodes:
        node = can_network.get(node_id)
        if node and node.is_supported and node_id not in failed:
            await mqtt_client.publish(
                node.availability_topic, payload=node.availability or "online"
            )


async def republish_all(mqtt_client, can_network, mqtt_topic_prefix):
    """Everything Home Assistant needs after it restarted or can2mqtt reconnected: discovery configs,
    can2mqtt's status, then (once Home Assistant subscribed) states and availability."""
    for entity in Entity.entities():
        await entity.publish_config(mqtt_client)
    await asyncio.sleep(HA_DISCOVERY_DELAY)
    await publish_can2mqtt_status(mqtt_client, mqtt_topic_prefix, "online")
    await republish_states(mqtt_client, can_network)


def refresh_eligible(node):
    """A node whose states state_refresher() may read: registered, online, not busy."""
    return (
        node.is_supported
        and node.is_initialized
        and node.register_task is None
        and node.availability == "online"
        and not node.firmware_upload_running
    )


async def refresh_node_states(mqtt_client, node):
    """--state-refresh-interval: read the node's entity states over SDO and publish them (TPDOs lost
    e.g. during a CAN gateway outage, issue #23). An SDO error skips the node until its next turn; it
    still sends heartbeats, so it isn't registered again and its availability isn't touched.
    """
    reload_count = node.reload_count
    for entity in Entity.entities():
        if entity.node.id != node.id:
            continue
        if node.reload_count != reload_count or not refresh_eligible(node):
            # rebooted (registration publishes its states), firmware upload started (it holds the SDO
            # lock for the whole image), went offline, ...
            return
        try:
            await entity.mqtt_initial_publish(mqtt_client)
        except (SdoAbortedError, SdoCommunicationError) as e:
            logger.warning(
                "node %02x: state refresh: can't read state of %r: %r",
                node.id,
                entity,
                e,
            )
            return


async def state_refresher(mqtt_client, can_network, interval):
    """Refresh one node at a time, round robin by node id, spread so each node is refreshed about once
    per interval (no SDO burst every interval). Not cancelled: it stops with the process.
    """
    last_id = -1
    while True:
        started = time.monotonic()
        delay = interval
        try:
            eligible = mqtt_client.connected and sorted(
                node_id
                for node_id in can_network.scanner.nodes
                if (node := can_network.get(node_id)) and refresh_eligible(node)
            )
            if eligible:
                delay = interval / len(eligible)
                last_id = next((i for i in eligible if i > last_id), eligible[0])
                logger.debug("node %02x: refreshing states", last_id)
                await refresh_node_states(mqtt_client, can_network.get(last_id))
        except Exception:
            logger.exception("state refresh: unknown exception")
        await asyncio.sleep(max(delay - (time.monotonic() - started), 0.1))


async def mqtt_reader(mqtt_client, can_network, mqtt_topic_prefix):
    NODE_CMD = re.compile(
        f"{mqtt_topic_prefix}/node_cmd_([0-9a-f]{{3}})/(nmt|firmware|write|update|log_level)(/.*)?$"
    )
    async with mqtt_client.messages() as messages:
        await mqtt_client.subscribe(f"{mqtt_topic_prefix}/#")
        async for message in messages:
            if len(message.payload) < 20:
                logger.debug("recv mqtt topic: %s %s", message.topic, message.payload)
            else:
                logger.debug(
                    "recv mqtt topic: %s payload len: %s",
                    message.topic,
                    len(message.payload),
                )

            if message.topic.value == f"{mqtt_topic_prefix}/nmt":
                await can_network.scanner.scan()
                continue

            if message.topic.value == f"{mqtt_topic_prefix}/status":
                if message.payload == b"online":
                    await republish_all(mqtt_client, can_network, mqtt_topic_prefix)
                continue

            entity = CommandMixin.get_entity_by_cmd_topic(message.topic.value)
            if entity:
                try:
                    cmd_key, value = entity.get_can_cmd(
                        message.topic.value, message.payload
                    )
                    logger.info(
                        "entity: %s cmd_key: %08x, value: %s",
                        entity,
                        cmd_key,
                        value,
                    )

                    subidx = (cmd_key >> 8) & 255
                    idx = cmd_key >> 16
                    var = entity.node.sdo[idx]
                    if subidx:
                        var = var[subidx]
                    await var.aset_raw(value)
                except Exception as e:
                    logger.error("%s", e)
            else:
                m = NODE_CMD.match(message.topic.value)
                match m and m.groups():
                    case (node_id, "nmt", _):
                        try:
                            cmd = parse_nmt_command(message.payload)
                        except ValueError:
                            logger.warning("invalid nmt command: %r", message.payload)
                            continue
                        send_nmt_command(can_network, int(node_id, 16), cmd)
                    case (node_id, "log_level", None):
                        name = RemoteLogLevelSelect.level_name(
                            message.payload.decode(errors="replace")
                        )
                        node = can_network.get(int(node_id, 16))
                        if name is None:
                            logger.warning("invalid log level: %r", message.payload)
                        elif not node or not getattr(node, "log_level_entity", None):
                            logger.warning("node %s: no remote logs", node_id)
                        else:
                            # not awaited: stopping the reader can wait for an SDO transfer
                            task = asyncio.create_task(
                                change_remote_log_level(mqtt_client, node, name)
                            )
                            background_tasks.add(task)
                            task.add_done_callback(background_tasks.discard)
                    case (node_id, "update", arg):
                        flags = int(arg[1:])
                        compress = bool(flags & 1)
                        node_id = int(node_id, 16)
                        node = can_network.get(node_id)
                        node.update_entity.disable_upload = True
                        await node.update_entity.publish_config(mqtt_client)
                        rev, path = FIRMWARE_MAP[node_id]
                        logger.info(
                            "firmware update, node_id: %02x, rev: %s, path: %s",
                            node_id,
                            rev,
                            path,
                        )
                        with open(path, "rb") as f:
                            asyncio.create_task(
                                firmware_upload(
                                    can_network,
                                    node_id,
                                    f.read(),
                                    mqtt_client,
                                    compress,
                                )
                            )
                    case (node_id, "firmware", arg):
                        flags = int(arg[1:])
                        compress = bool(flags & 1)
                        asyncio.create_task(
                            firmware_upload(
                                can_network,
                                int(node_id, 16),
                                message.payload,
                                mqtt_client,
                                compress,
                            )
                        )
                    case (node_id, "write", arg):
                        arg = arg[1:]
                        try:
                            node_id = int(node_id, 16)
                            dest = [int(i, 16) for i in arg.split(":")]
                            index = dest[0]
                            start_subidx = dest[1] if len(dest) > 1 else 0
                        except ValueError:
                            logger.warning("invalid write command: %s", message.payload)
                            continue
                        try:
                            data = [
                                int(v, 16) for v in re.split(b"[ ,]+", message.payload)
                            ]
                            logger.info(
                                f"write to node {node_id} at index: {index:04x}:{start_subidx:02x}, data: {data}"
                            )
                            for subidx, value in enumerate(data, start_subidx):
                                await (
                                    can_network[node_id]
                                    .sdo[index][subidx]
                                    .aset_raw(value)
                                )
                        except SdoAbortedError as e:
                            logger.error("sdo error: %s", e)
                    case _:
                        if m:
                            logger.warning("unknown command: %s", m)


def get_can2mqtt_status_topic(mqtt_topic_prefix):
    return f"{mqtt_topic_prefix}/can2mqtt/status"


async def publish_can2mqtt_status(mqtt_client, mqtt_topic_prefix, status):
    status_topic = get_can2mqtt_status_topic(mqtt_topic_prefix)
    await mqtt_client.publish(status_topic, payload=status, retain=False)


class FirmwareHandler(firmware_scanner.BaseFirmwareEventHandler):
    def __init__(self, can_network, mqtt_client):
        super().__init__()
        self.can_network = can_network
        self.mqtt_client = mqtt_client

    def publish_version(self, node_id, ver):
        node = self.can_network.get(node_id)
        if node and node.update_entity:
            asyncio.create_task(
                node.update_entity.publish_version(self.mqtt_client, ver)
            )

    def _update(self, node_id):
        """FIRMWARE_MAP from the node's files, then the version to Home Assistant (the same one the node's
        registration publishes)."""
        files = FIRMWARE_FILES.get(node_id)
        if files:
            path, ver = max(files.items(), key=lambda item: item[1])
            FIRMWARE_MAP[node_id] = (ver, path)
        else:
            FIRMWARE_FILES.pop(node_id, None)
            FIRMWARE_MAP.pop(node_id, None)
        self.publish_version(node_id, FIRMWARE_MAP[node_id][0] if node_id in FIRMWARE_MAP else None)

    def on_delete_firmware(self, path):
        path = str(path)
        logger.info("remove firmware: %s", path)
        for node_id in [n for n, files in FIRMWARE_FILES.items() if path in files]:
            del FIRMWARE_FILES[node_id][path]
            self._update(node_id)

    def on_new_firmware(self, path, node_id, ver):
        # a rewritten file replaces what was known about it, whatever its version: it's what an install sends
        path = str(path)
        logger.info("new_firmware: %s, node_id: %s, ver: %s", path, node_id, ver)
        for other in [n for n, files in FIRMWARE_FILES.items() if path in files and n != node_id]:
            del FIRMWARE_FILES[other][path]  # the file now holds another node's firmware
            self._update(other)
        FIRMWARE_FILES[node_id][path] = ver
        self._update(node_id)


async def mqtt_session(mqtt_client, can_network, mqtt_topic_prefix, make_client):
    """Connects to the broker, and again after a refused or lost connection (issue #17): retried with a
    growing delay, never gives up. Each connection gets a new aiomqtt client (aiomqtt 1.x doesn't reconnect
    a client properly after an unexpected disconnect). After connecting, everything is republished in the
    background while mqtt_reader() handles commands; mqtt_reader() isn't cancelled on a disconnect, it
    ends by itself between messages (never inside an SDO transfer)."""
    delay = MQTT_RECONNECT_DELAY
    while True:
        try:
            async with make_client() as client:
                mqtt_client.client = client
                delay = MQTT_RECONNECT_DELAY
                logger.info("MQTT connected")
                await publish_can2mqtt_status(mqtt_client, mqtt_topic_prefix, "online")
                task = asyncio.create_task(
                    republish_all(mqtt_client, can_network, mqtt_topic_prefix)
                )
                background_tasks.add(task)
                task.add_done_callback(_log_background_exception)
                await mqtt_reader(mqtt_client, can_network, mqtt_topic_prefix)
        except aiomqtt.MqttError as e:
            logger.warning("MQTT: %s, reconnecting in %.0f s", e, delay)
        finally:
            mqtt_client.client = None
        await asyncio.sleep(delay)
        delay = min(delay * 2, MQTT_RECONNECT_MAX_DELAY)


def _log_background_exception(task):
    background_tasks.discard(task)
    if not task.cancelled() and task.exception():
        logger.error("background task failed", exc_info=task.exception())


async def start(
    mqtt_server="localhost",
    interface=None,
    channel=None,
    bitrate=125000,
    mqtt_topic_prefix="homeassistant",
    sdo_response_timeout=None,
    sdo_max_retries=None,
    firmware_dir=None,
    interface_opts_json=None,
    watchdog_timeout=60,
    remote_log_level="NONE",
    max_parallel_registrations=4,
    state_refresh_interval=0,
    **kwargs,
):
    global watchdog_timer, remote_log_mode
    watchdog_timer = WatchdogTimer(watchdog_timeout)
    remote_log_mode = remote_log_level.upper()
    if remote_log_mode not in remote_logs.REMOTE_LOG_LEVEL_CHOICES:
        raise ValueError(f"invalid remote_log_level: {remote_log_level}")
    if max_parallel_registrations < 1:
        raise ValueError(
            f"invalid max_parallel_registrations: {max_parallel_registrations}"
        )
    if state_refresh_interval < 0:
        raise ValueError(f"invalid state_refresh_interval: {state_refresh_interval}")

    mqtt_server, extra_auth = parse_mqtt_server_url(mqtt_server)
    will = aiomqtt.Will(
        get_can2mqtt_status_topic(mqtt_topic_prefix), b"offline", 1, retain=True
    )
    logger.info("server: %s, extra_auth: %s", mqtt_server, redact_auth(extra_auth))
    mqtt_client = MqttConnection()
    can_network = canopen.Network()
    # can_network.listeners.append(lambda msg: logger.debug("%s", msg))
    loop = asyncio.get_running_loop()

    if interface_opts_json:
        can_kwargs = json.loads(interface_opts_json)
    else:
        can_kwargs = {}
    can_network.connect(
        loop=loop,
        interface=interface,
        channel=channel,
        bitrate=bitrate,
        **can_kwargs,
    )

    if firmware_dir:
        firmware_scanner.init(
            loop, firmware_dir, FirmwareHandler(can_network, mqtt_client)
        )

    # the CAN side runs for the whole process, independent of the MQTT connection
    session = asyncio.create_task(
        mqtt_session(
            mqtt_client,
            can_network,
            mqtt_topic_prefix,
            lambda: aiomqtt.Client(mqtt_server, will=will, **extra_auth),
        )
    )
    tasks = [session]
    if state_refresh_interval > 0:
        logger.info("state refresh interval: %ss", state_refresh_interval)
        tasks.append(state_refresher(mqtt_client, can_network, state_refresh_interval))
    try:
        await asyncio.gather(
            *tasks,
            can_reader(
                can_network,
                mqtt_client,
                mqtt_topic_prefix=mqtt_topic_prefix,
                semaphore=asyncio.Semaphore(max_parallel_registrations),
                sdo_response_timeout=sdo_response_timeout,
                sdo_max_retries=sdo_max_retries,
            ),
        )
    except QuitException as e:
        logger.info("quitting: %s, exit_code: %d", e, e.exit_code)
        return e.exit_code
    finally:
        # while the session's connection is still up (gather doesn't cancel it)
        logger.info("publishing offline status")
        for node_id in can_network.scanner.nodes:
            node = can_network.get(node_id)
            if node and node.is_supported:
                await mqtt_client.publish(node.availability_topic, payload="offline")
        await publish_can2mqtt_status(mqtt_client, mqtt_topic_prefix, "offline")
        session.cancel()
        try:
            await session
        except (asyncio.CancelledError, aiomqtt.MqttError):
            pass
