import argparse
import asyncio
import logging
import sys

import coloredlogs
import can2mqtt
import can


def main():
    logging.getLogger("canopen.pdo.base").level = logging.WARNING

    # patch bug in canopen-async
    asyncio.iscouroutine = asyncio.iscoroutine

    parser = argparse.ArgumentParser(
        prog="can2mqtt",
        description="CAN to MQTT converter",
    )
    parser.add_argument("-s", "--mqtt-server")
    parser.add_argument("-i", "--interface")
    parser.add_argument("-c", "--channel")
    parser.add_argument("-b", "--bitrate")
    parser.add_argument("-j", "--interface-opts-json")
    parser.add_argument("-l", "--log-level", default="INFO")
    parser.add_argument("-t", "--mqtt-topic-prefix")
    parser.add_argument("-d", "--sdo-response-timeout", type=float)
    parser.add_argument("-r", "--sdo-max-retries", type=int)
    parser.add_argument("-f", "--firmware-dir")
    parser.add_argument("-w", "--watchdog-timeout", type=int)
    parser.add_argument(
        "-p",
        "--max-parallel-registrations",
        type=int,
        help="how many nodes are registered at the same time (default: 4)",
    )
    parser.add_argument(
        "--state-refresh-interval",
        type=float,
        help="re-read and publish every node's entity states over SDO about once every N seconds, one node "
        "at a time, a safety net for lost state updates (default 0: off)",
    )
    parser.add_argument(
        "--remote-log-level",
        type=str.upper,
        choices=can2mqtt.remote_logs.REMOTE_LOG_LEVEL_CHOICES,
        help="ESPHome log level to subscribe nodes with remote_logs: to, until a level is chosen with the "
        "node's 'Remote log level' select in Home Assistant; NONE (default): not subscribed, AUTO: each node's "
        "remote_logs: level",
    )
    args = parser.parse_args()

    config_overrides = {
        k: v for k, v in vars(args).items() if v is not None
    }

    config = can.util.load_config(config=config_overrides)

    coloredlogs.DEFAULT_LOG_FORMAT = (
        "%(asctime)s %(name)-18s %(levelname)s %(message)s"
    )
    coloredlogs.DEFAULT_LEVEL_STYLES.update(
        {"debug": {"color": 8}, "info": {"color": "green"}}
    )
    coloredlogs.install(level=args.log_level)

    sys.exit(asyncio.run(can2mqtt.start(**config)))
