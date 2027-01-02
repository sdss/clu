#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2027-01-01
# @Filename: test_stream_keeper.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import importlib.util
import os
import pathlib
import socket
import subprocess
import sys

import pytest

from clu import AMQPActor, AMQPClient


SCRIPT = pathlib.Path(__file__).parents[1] / "scripts" / "clu-stream-keeper.py"
STREAM = "test_archive"


def load_script():
    """Imports the script, which is not part of the package."""

    spec = importlib.util.spec_from_file_location("clu_stream_keeper", SCRIPT)
    assert spec and spec.loader

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


keeper = load_script()


@pytest.fixture
async def args(rabbitmq):
    """Arguments to connect to the test broker. Deletes the stream at the end."""

    yield keeper.parse_args(["--port", str(rabbitmq.url.port), "--stream", STREAM])

    channel = await rabbitmq.channel()
    await channel.queue_delete(STREAM)


async def check(args, password="guest"):
    await asyncio.to_thread(keeper.check, args, password)


async def read_stream(rabbitmq, n_messages: int):
    """Returns the first messages in the stream."""

    channel = await rabbitmq.channel()
    await channel.set_qos(prefetch_count=10)
    stream = await channel.get_queue(STREAM, ensure=False)

    messages = []
    done = asyncio.Event()

    async def callback(message):
        await message.ack()
        messages.append(message)
        if len(messages) == n_messages:
            done.set()

    await stream.consume(callback, arguments={"x-stream-offset": "first"})
    await asyncio.wait_for(done.wait(), 5)
    await channel.close()

    return messages


def test_exchange_matches_clu():
    assert keeper.EXCHANGE == AMQPClient.__EXCHANGE_NAME__


async def test_archives_replies(args, rabbitmq, amqp_client, amqp_actor):
    replies = []
    amqp_client.add_reply_callback(replies.append)

    # The exchange has been declared by the actor. This fails if it does not match.
    await check(args)
    await amqp_client.send_command("amqp_actor", "ping")

    heartbeat, running, done = await read_stream(rabbitmq, 3)

    assert heartbeat.headers["sender"] == "stream-keeper"
    assert heartbeat.headers["message_code"] == "d"
    assert heartbeat.headers["command_id"] is None
    assert heartbeat.headers["internal"] is True
    assert heartbeat.content_type == "text/json"
    assert heartbeat.timestamp is not None

    assert running.headers["message_code"] == ">"
    assert done.headers["sender"] == "amqp_actor"
    assert b"Pong." in done.body

    # The clients do not receive the heartbeat.
    assert {reply.sender for reply in replies} == {"amqp_actor"}


async def test_actor_starts_after_keeper(args):
    await check(args)

    # This fails if the exchange declared by the script is not the one in TopicListener.
    actor = AMQPActor(name="late_actor", port=args.port)
    await actor.start()
    assert actor.is_connected()
    await actor.stop()


async def test_actor_not_connected_still_fails(args, amqp_client):
    await check(args)

    command = await asyncio.wait_for(amqp_client.send_command("other", "ping"), 2)
    assert command.status.did_fail


async def test_restores_stream(args, rabbitmq, amqp_client):
    await check(args)

    channel = await rabbitmq.channel()
    await channel.queue_delete(STREAM)
    await amqp_client.send_command("amqp_actor", "ping")

    await check(args)
    await amqp_client.send_command("amqp_actor", "ping")
    assert len(await read_stream(rabbitmq, 3)) == 3


async def test_does_not_replace_stream(args, rabbitmq):
    await check(args)

    args.max_age = "1D"
    with pytest.raises(keeper.AMQPError, match="406 PRECONDITION_FAILED"):
        await check(args)

    assert len(await read_stream(rabbitmq, 1)) == 1


async def test_bad_password(args):
    with pytest.raises(keeper.AMQPError, match="403 ACCESS_REFUSED"):
        await check(args, password="bad-password")


def test_broker_not_running(unused_tcp_port):
    args = keeper.parse_args(["--port", str(unused_tcp_port)])
    with pytest.raises(ConnectionRefusedError):
        keeper.check(args, "guest")


def test_broker_not_responding(monkeypatch):
    monkeypatch.setattr(keeper, "TIMEOUT", 0.1)

    with socket.create_server(("localhost", 0)) as server:
        args = keeper.parse_args(["--port", str(server.getsockname()[1])])
        with pytest.raises(socket.timeout):
            keeper.check(args, "guest")


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"", "closed the connection"),
        (b"\x01\x00\x00\x00\x00\x00\x04\x00\x0a\x00\x0a\x00", "invalid frame"),
        (b"\x01\x00\x00\x00\x00\x00\x04\x00\x0a\x00\x1e\xce", "expected method"),
        # A heartbeat, which is ignored.
        (b"\x08\x00\x00\x00\x00\x00\x00\xce", "closed the connection"),
    ],
)
def test_bad_response(mocker, data, error):
    chunks = [data[i : i + 1] for i in range(len(data))]
    fake_socket = mocker.patch.object(keeper.socket, "create_connection").return_value
    fake_socket.recv.side_effect = lambda size: chunks.pop(0) if chunks else b""

    with pytest.raises(keeper.AMQPError, match=error):
        keeper.check(keeper.parse_args([]), "guest")

    fake_socket.close.assert_called_once()


def test_run_continues_after_error(mocker, caplog):
    caplog.set_level("INFO")

    error = ConnectionRefusedError("refused")
    mocker.patch.object(keeper, "check", side_effect=[None, None, error, None])
    sleep = mocker.patch.object(
        keeper.time,
        "sleep",
        side_effect=[None, None, None, KeyboardInterrupt],
    )

    with pytest.raises(KeyboardInterrupt):
        keeper.run(keeper.parse_args(["--interval", "5"]), "guest")

    sleep.assert_called_with(5)
    assert [record.levelname for record in caplog.records] == ["INFO", "ERROR", "INFO"]
    assert "NOT recording: refused" in caplog.text


@pytest.mark.parametrize("password", ["guest", "bad-password"])
async def test_script_without_dependencies(args, password):
    # -I and -S ignore the installed packages.
    command = [sys.executable, "-I", "-S", str(SCRIPT), "--once"]
    command += ["--port", str(args.port), "--stream", STREAM]

    env = {**os.environ, "CLU_RABBITMQ_PASSWORD": password, "JOURNAL_STREAM": "1:1"}
    result = await asyncio.to_thread(
        subprocess.run,
        command,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    stderr = str(result.stderr)

    if password == "guest":
        assert result.returncode == 0
        assert stderr == f"<6>INFO: Stream '{STREAM}' is recording.\n"
    else:
        assert result.returncode == 1
        assert stderr.startswith("<3>ERROR: ")
        assert "ACCESS_REFUSED" in stderr
        assert password not in stderr
