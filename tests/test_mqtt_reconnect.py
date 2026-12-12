"""MQTT connection refused or lost: can2mqtt reconnects, the CAN side goes on (issue #17)."""

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import aiomqtt
from aiomqtt.error import MqttConnectError
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from can2mqtt import can2mqtt as c2m  # noqa: E402
from test_registration import FakeEntity, fake_node  # noqa: E402

PREFIX = "homeassistant"


class FakeClient:
    """aiomqtt.Client of one connection: refused, or connected until `lost` is set."""

    def __init__(self, broker, refuse=False):
        self.broker, self.refuse = broker, refuse
        self.published = []
        self.lost = asyncio.Event()

    async def __aenter__(self):
        if self.refuse:
            raise MqttConnectError(5)
        self.broker.connected.append(self)
        return self

    async def __aexit__(self, *exc):
        pass

    async def publish(self, topic, payload=None, *args, **kwargs):
        if self.lost.is_set():
            raise aiomqtt.MqttCodeError(4, "Could not publish message")
        self.published.append((topic, payload))

    async def subscribe(self, topic):
        self.broker.subscribed.append(topic)

    @asynccontextmanager
    async def messages(self):
        async def gen():
            await self.lost.wait()
            raise aiomqtt.MqttError("Disconnected during message iteration")
            yield

        yield gen()


class FakeBroker:
    def __init__(self, refusals=0):
        self.refusals = refusals
        self.connected, self.subscribed = [], []

    def make_client(self):
        if self.refusals:
            self.refusals -= 1
            return FakeClient(self, refuse=True)
        return FakeClient(self)


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(c2m, "MQTT_RECONNECT_DELAY", 0.01)
    monkeypatch.setattr(c2m, "MQTT_RECONNECT_MAX_DELAY", 0.02)
    monkeypatch.setattr(c2m, "HA_DISCOVERY_DELAY", 0.0)


def registered_node(node_id, availability="online"):
    node = fake_node(node_id)
    node.is_supported = node.is_initialized = True
    node.availability = availability
    return node


class ConfigEntity(FakeEntity):
    async def publish_config(self, mqtt_client):
        await mqtt_client.publish(f"config/{self.node.id}", "{}")

    async def mqtt_initial_publish(self, mqtt_client):
        await super().mqtt_initial_publish(mqtt_client)
        await mqtt_client.publish(f"state/{self.node.id}", "1")


def network_of(*nodes):
    nodes = {node.id: node for node in nodes}
    return SimpleNamespace(scanner=SimpleNamespace(nodes=list(nodes)), get=nodes.get)


async def wait_for(cond, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.005)


def test_publish_while_disconnected_is_dropped():
    conn = c2m.MqttConnection()
    asyncio.run(conn.publish("t", "x"))  # no client: no exception
    assert not conn.connected

    broker = FakeBroker()
    client = broker.make_client()
    client.lost.set()  # publishing fails like a connection that just went away
    conn.client = client
    asyncio.run(conn.publish("t", "x"))


def test_refused_then_lost_connection_reconnects_and_republishes(fast, monkeypatch):
    calls = []
    online, offline = registered_node(2), registered_node(3, availability="offline")
    entities = [ConfigEntity(online, calls), ConfigEntity(offline, calls)]
    monkeypatch.setattr(c2m.Entity, "entities", classmethod(lambda cls: entities))
    network = network_of(online, offline)
    broker = FakeBroker(refusals=2)
    conn = c2m.MqttConnection()

    async def run():
        session = asyncio.create_task(
            c2m.mqtt_session(conn, network, PREFIX, broker.make_client)
        )
        await wait_for(
            lambda: broker.connected
            and ("state/2", "1") in broker.connected[0].published
        )
        first = broker.connected[0]
        first.lost.set()  # broker restarted
        await wait_for(lambda: not conn.connected or len(broker.connected) > 1)
        await conn.publish("dropped", "x")  # between connections, or on the new one
        await wait_for(
            lambda: len(broker.connected) == 2
            and ("state/2", "1") in broker.connected[1].published
        )
        session.cancel()
        return first, broker.connected[1]

    first, second = asyncio.run(run())
    for client in first, second:
        assert ("config/2", "{}") in client.published and (
            "config/3",
            "{}",
        ) in client.published
        assert (f"{PREFIX}/can2mqtt/status", "online") in client.published
        # the offline node isn't read and stays offline
        assert ("state/3", "1") not in client.published
        assert (offline.availability_topic, "offline") in client.published
        assert (online.availability_topic, "online") in client.published
    assert broker.subscribed == [f"{PREFIX}/#"] * 2
    assert online.is_initialized and offline.is_initialized  # not registered again


def test_watchdog_exit_still_returns_its_code_and_publishes_offline(fast, monkeypatch):
    broker = FakeBroker()
    monkeypatch.setattr(c2m.aiomqtt, "Client", lambda *a, **kw: broker.make_client())

    class Network:
        def __init__(self):
            self.scanner = SimpleNamespace(nodes=[])

        def connect(self, **kwargs):
            pass

        def get(self, node_id):
            return None

    monkeypatch.setattr(c2m.canopen, "Network", Network)

    async def can_reader(can_network, mqtt_client, **kwargs):
        await wait_for(lambda: mqtt_client.connected)
        raise c2m.QuitException("watchdog timeout", c2m.WATCHDOG_TIMEOUT_EXIT_CODE)

    monkeypatch.setattr(c2m, "can_reader", can_reader)
    assert asyncio.run(c2m.start()) == c2m.WATCHDOG_TIMEOUT_EXIT_CODE
    assert broker.connected[0].published[-1] == (f"{PREFIX}/can2mqtt/status", "offline")
