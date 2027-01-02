#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2027-01-01
# @Filename: clu-stream-keeper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

"""Keeps the replies of the CLU actors being archived in a RabbitMQ stream.

Creates the stream, binds it to the exchange used by the actors, and checks
periodically that it accepts messages. It is the broker that stores the messages, so
they are not lost if this script is not running while the stream and its binding exist.

The stream is never deleted. If it already exists with other limits the checks fail,
and it must be deleted manually, which loses the messages that it contains.

This script is a single file that only needs Python 3.9 or later, without CLU or any
other package, so it includes the small part of the AMQP 0-9-1 protocol that it uses.
It is meant to run as a service. See clu-stream-keeper.service.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import struct
import sys
import time


log = logging.getLogger("clu-stream-keeper")

# These must match the exchange declared by clu.protocol.TopicListener.
EXCHANGE = "sdss_exchange"
EXCHANGE_TYPE = "topic"

# Do not bind the commands. The broker would deliver them to the stream and then the
# clients would not know that an actor is not connected.
ROUTING_KEY = "reply.#"

SENDER = "stream-keeper"
SEGMENT_BYTES = 50_000_000  # RabbitMQ only removes complete segments.
TIMEOUT = 15.0  # Seconds to wait for each reply from the broker.

# Types of frames.
METHOD, HEADER, BODY, HEARTBEAT = 1, 2, 3, 8
FRAME_END = b"\xce"

# Methods, as (class, method). See https://www.rabbitmq.com/amqp-0-9-1-reference.
CONNECTION_START, CONNECTION_START_OK = (10, 10), (10, 11)
CONNECTION_TUNE, CONNECTION_TUNE_OK = (10, 30), (10, 31)
CONNECTION_OPEN, CONNECTION_OPEN_OK = (10, 40), (10, 41)
CONNECTION_CLOSE, CONNECTION_CLOSE_OK = (10, 50), (10, 51)
CHANNEL_OPEN, CHANNEL_OPEN_OK = (20, 10), (20, 11)
CHANNEL_CLOSE = (20, 40)
EXCHANGE_DECLARE, EXCHANGE_DECLARE_OK = (40, 10), (40, 11)
QUEUE_DECLARE, QUEUE_DECLARE_OK = (50, 10), (50, 11)
QUEUE_BIND, QUEUE_BIND_OK = (50, 20), (50, 21)
BASIC_PUBLISH, BASIC_ACK = (60, 40), (60, 80)
CONFIRM_SELECT, CONFIRM_SELECT_OK = (85, 10), (85, 11)


class AMQPError(Exception):
    """The broker refused an operation or sent something unexpected."""


def short_string(value: str) -> bytes:
    """Encodes a string of up to 255 bytes."""

    data = value.encode()
    return struct.pack(">B", len(data)) + data


def long_string(data: bytes) -> bytes:
    """Encodes a string of any length."""

    return struct.pack(">I", len(data)) + data


def table(values: dict) -> bytes:
    """Encodes a dictionary. Only supports the types used in this script."""

    data = b""
    for key, value in values.items():
        data += short_string(key)
        if value is None:
            data += b"V"
        elif isinstance(value, bool):  # Before int, since it is a subclass.
            data += b"t" + struct.pack(">?", value)
        elif isinstance(value, int):
            data += b"l" + struct.pack(">q", value)
        elif isinstance(value, dict):
            data += b"F" + table(value)
        else:
            data += b"S" + long_string(str(value).encode())

    return long_string(data)


class Connection:
    """A minimal blocking AMQP connection, with a single channel."""

    def __init__(self, host: str, port: int, user: str, password: str, vhost: str):
        self.socket = socket.create_connection((host, port), timeout=TIMEOUT)

        try:
            self._open(user, password, vhost)
        except BaseException:
            self.socket.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            # Otherwise the broker logs a warning each time.
            arguments = struct.pack(">H", 200) + short_string("") + bytes(4)
            self.call(CONNECTION_CLOSE, arguments, CONNECTION_CLOSE_OK, channel=0)
        except (AMQPError, OSError):
            pass
        finally:
            self.socket.close()

    def _open(self, user: str, password: str, vhost: str):
        self.socket.sendall(b"AMQP\x00\x00\x09\x01")
        self.wait(CONNECTION_START)

        # With this capability the broker explains why the login failed.
        properties = {
            "product": "clu-stream-keeper",
            "capabilities": {"authentication_failure_close": True},
        }
        tune = self.call(
            CONNECTION_START_OK,
            table(properties)
            + short_string("PLAIN")
            + long_string(f"\0{user}\0{password}".encode())
            + short_string("en_US"),
            CONNECTION_TUNE,
            channel=0,
        )

        # Accept the limits of the broker, but without heartbeats. The connection is
        # only used for a moment and all the operations have a timeout.
        channel_max, frame_max, _ = struct.unpack(">HIH", tune[:8])
        limits = struct.pack(">HIH", channel_max, frame_max, 0)
        self.send(CONNECTION_TUNE_OK, limits, channel=0)

        arguments = short_string(vhost) + short_string("") + b"\0"
        self.call(CONNECTION_OPEN, arguments, CONNECTION_OPEN_OK, channel=0)
        self.call(CHANNEL_OPEN, short_string(""), CHANNEL_OPEN_OK)

    def _send_frame(self, kind: int, channel: int, payload: bytes):
        header = struct.pack(">BHI", kind, channel, len(payload))
        self.socket.sendall(header + payload + FRAME_END)

    def _read(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.socket.recv(size - len(data))
            if not chunk:
                raise AMQPError("the broker closed the connection")
            data += chunk
        return data

    def send(self, method: tuple[int, int], arguments: bytes, channel: int = 1):
        """Sends a method."""

        self._send_frame(METHOD, channel, struct.pack(">HH", *method) + arguments)

    def wait(self, expected: tuple[int, int]) -> bytes:
        """Waits for a method and returns its arguments."""

        while True:
            kind, _, size = struct.unpack(">BHI", self._read(7))
            payload = self._read(size)
            if self._read(1) != FRAME_END:
                raise AMQPError("received an invalid frame")

            if kind == HEARTBEAT:
                continue

            method = struct.unpack(">HH", payload[:4]) if kind == METHOD else None
            if method == expected:
                return payload[4:]

            if method in (CONNECTION_CLOSE, CHANNEL_CLOSE):
                code, length = struct.unpack(">HB", payload[4:7])
                reason = payload[7 : 7 + length].decode(errors="replace")
                raise AMQPError(f"{code} {reason}")

            raise AMQPError(f"expected method {expected} but received {method}")

    def call(
        self,
        method: tuple[int, int],
        arguments: bytes,
        expected: tuple[int, int],
        channel: int = 1,
    ) -> bytes:
        """Sends a method and waits for the response."""

        self.send(method, arguments, channel=channel)
        return self.wait(expected)

    def declare_exchange(self, name: str, kind: str):
        """Declares an exchange that is not durable and is deleted if not used."""

        auto_delete = b"\x04"
        arguments = bytes(2) + short_string(name) + short_string(kind)
        arguments += auto_delete + table({})
        self.call(EXCHANGE_DECLARE, arguments, EXCHANGE_DECLARE_OK)

    def declare_queue(self, name: str, queue_arguments: dict):
        """Declares a durable queue."""

        durable = b"\x02"
        arguments = bytes(2) + short_string(name) + durable + table(queue_arguments)
        self.call(QUEUE_DECLARE, arguments, QUEUE_DECLARE_OK)

    def bind_queue(self, queue: str, exchange: str, routing_key: str):
        """Binds a queue to an exchange."""

        arguments = bytes(2) + short_string(queue) + short_string(exchange)
        arguments += short_string(routing_key) + b"\0" + table({})
        self.call(QUEUE_BIND, arguments, QUEUE_BIND_OK)

    def publish(self, queue: str, body: bytes, headers: dict, timestamp: int):
        """Sends a JSON message to a queue and waits until the broker has stored it."""

        self.call(CONFIRM_SELECT, b"\0", CONFIRM_SELECT_OK)

        # The default exchange delivers to the queue with the name of the routing key.
        # If it does not exist the message is returned, which wait() does not expect.
        mandatory = b"\x01"
        arguments = bytes(2) + short_string("") + short_string(queue) + mandatory
        self.send(BASIC_PUBLISH, arguments)

        # The flags mark the properties included: content type, headers, and timestamp.
        flags = 0x8000 | 0x2000 | 0x0040
        properties = struct.pack(">HHQH", BASIC_PUBLISH[0], 0, len(body), flags)
        properties += short_string("text/json") + table(headers)
        properties += struct.pack(">Q", timestamp)
        self._send_frame(HEADER, 1, properties)
        self._send_frame(BODY, 1, body)

        self.wait(BASIC_ACK)


def check(args: argparse.Namespace, password: str):
    """Creates the stream and its binding, if needed, and checks that it works.

    Raises an exception if the stream is not recording.

    """

    with Connection(args.host, args.port, args.user, password, args.vhost) as broker:
        # These do nothing if the exchange, the stream, and the binding already exist.
        broker.declare_exchange(args.exchange, EXCHANGE_TYPE)
        broker.declare_queue(
            args.stream,
            {
                "x-queue-type": "stream",
                "x-max-age": args.max_age,
                "x-max-length-bytes": args.max_bytes,
                "x-stream-max-segment-size-bytes": SEGMENT_BYTES,
            },
        )
        broker.bind_queue(args.stream, args.exchange, ROUTING_KEY)

        # A message with the format of a reply, but sent only to the stream.
        now = int(time.time())
        broker.publish(
            args.stream,
            json.dumps({"heartbeat": now}).encode(),
            headers={
                "message_code": "d",
                "commander_id": None,
                "command_id": None,
                "sender": SENDER,
                "internal": True,
                "x-stream-filter-value": SENDER,
            },
            timestamp=now,
        )


def run(args: argparse.Namespace, password: str):
    """Checks the stream periodically. Errors are logged but do not stop it."""

    was_recording = False

    while True:
        try:
            check(args, password)
            if not was_recording:
                log.info("Stream %r is recording.", args.stream)
            was_recording = True
        except Exception as err:
            log.error("Stream %r is NOT recording: %s", args.stream, err or repr(err))
            was_recording = False

        time.sleep(args.interval)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses the command line arguments."""

    parser = argparse.ArgumentParser(
        description="Keeps the replies of the CLU actors being archived in a RabbitMQ "
        "stream. The password is read from the environment variable "
        "CLU_RABBITMQ_PASSWORD (default: guest).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    add = parser.add_argument
    add("--host", default="localhost", help="host of the broker")
    add("--port", type=int, default=5672, help="port of the broker")
    add("--user", default="guest", help="user to connect to the broker")
    add("--vhost", default="/", help="virtual host")
    add("--exchange", default=EXCHANGE, help="exchange used by the actors")
    add("--stream", default="clu_archive", help="name of the stream")
    add("--max-age", default="7D", help="how long to keep the messages")
    add("--max-bytes", type=int, default=20_000_000_000, help="size of the stream")
    add("--interval", type=float, default=30, help="seconds between checks")
    add("--once", action="store_true", help="check once; fail if it is not recording")

    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    password = os.environ.get("CLU_RABBITMQ_PASSWORD", "guest")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if "JOURNAL_STREAM" in os.environ:
        # systemd converts these prefixes to the priority of the message.
        logging.addLevelName(logging.INFO, "<6>INFO")
        logging.addLevelName(logging.ERROR, "<3>ERROR")

    if not args.once:
        run(args, password)

    try:
        check(args, password)
    except Exception as err:
        log.error("Stream %r is NOT recording: %s", args.stream, err or repr(err))
        return 1

    log.info("Stream %r is recording.", args.stream)
    return 0


if __name__ == "__main__":
    sys.exit(main())
