#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-23
# @Filename: test_amqp_reconnect.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import time

import aio_pika
import aiormq
import pytest

from clu import AMQPActor, AMQPClient, CluError
from clu.exceptions import CluWarning
from clu.protocol import TopicListener

from .rabbitmq import get_rabbitmq_proc_fixture


# A broker that can be stopped without affecting other tests.
own_rabbitmq_proc = get_rabbitmq_proc_fixture(scope="function")


@pytest.fixture(autouse=True)
def fast_monitor(monkeypatch):
    monkeypatch.setattr(AMQPClient, "MONITOR_INTERVAL", 0.1)


async def wait_until(condition, timeout: float = 10):
    """Waits until a condition is true."""

    start = time.monotonic()
    while not condition():
        assert time.monotonic() - start < timeout, "timed out waiting for condition."
        await asyncio.sleep(0.02)


async def assert_ping(client: AMQPClient):
    """Checks that the actor receives commands and the client the replies."""

    cmd = await asyncio.wait_for(client.send_command("amqp_actor", "ping"), 5)
    assert cmd.status.did_succeed
    assert cmd.replies[-1].message == {"text": "Pong."}


async def test_healthy_connection_is_kept(amqp_actor, amqp_client):
    connection = amqp_actor.connection.connection

    await asyncio.sleep(0.5)

    assert await amqp_actor.connection.is_healthy()
    assert amqp_actor.connection.connection is connection


async def test_reconnect_closed(amqp_actor, amqp_client):
    monitor_task = amqp_actor._monitor_connection_task
    old_connection = amqp_actor.connection.connection
    old_queue = amqp_actor.commands_queue

    run_forever = asyncio.create_task(amqp_actor.run_forever())

    await old_connection.close()
    assert amqp_actor.is_connected() is False

    await wait_until(lambda: amqp_actor.commands_queue is not old_queue)

    assert amqp_actor.is_connected() is True
    assert amqp_actor.connection.connection is not old_connection
    assert amqp_actor.replies_queue in amqp_actor.connection.queues
    assert len(amqp_actor.connection.queues) == 2
    await assert_ping(amqp_client)

    # The same monitor is still running, and can reconnect again.
    assert amqp_actor._monitor_connection_task is monitor_task
    assert not monitor_task.done()
    old_queue = amqp_actor.commands_queue
    await amqp_actor.connection.connection.close()
    await wait_until(lambda: amqp_actor.commands_queue is not old_queue)
    await assert_ping(amqp_client)

    # run_forever() survives the reconnections and exits when the actor is stopped.
    await asyncio.sleep(1.1)
    assert not run_forever.done()
    await amqp_actor.stop()
    await asyncio.wait_for(run_forever, 3)
    assert monitor_task.done()


async def test_reconnect_closed_during_check(amqp_actor, amqp_client, mocker):
    # Closing the connection while the monitor waits for the broker makes aiormq raise
    # a CancelledError, which must not finish the monitor.
    monitor_task = amqp_actor._monitor_connection_task
    old_queue = amqp_actor.commands_queue

    check_queues = amqp_actor.connection._check_queues
    checking = asyncio.Event()

    async def notify_and_check():
        checking.set()
        return await check_queues()

    mocker.patch.object(amqp_actor.connection, "_check_queues", notify_and_check)
    await asyncio.wait_for(checking.wait(), 5)
    await asyncio.sleep(0)

    await amqp_actor.connection.connection.close()

    await wait_until(lambda: amqp_actor.commands_queue is not old_queue)
    assert not monitor_task.done()
    await assert_ping(amqp_client)


async def test_reconnect_queue_deleted(amqp_actor, amqp_client):
    old_queue = amqp_actor.commands_queue

    channel = await amqp_actor.connection.connection.channel()
    await channel.queue_delete(old_queue.name)
    assert not await amqp_actor.connection.is_healthy()

    # The connection itself is fine.
    assert amqp_actor.is_connected()

    await wait_until(lambda: amqp_actor.commands_queue is not old_queue)
    await assert_ping(amqp_client)


async def test_reconnect_consumer_cancelled(amqp_actor, amqp_client):
    old_queue = amqp_actor.commands_queue

    await old_queue.cancel(amqp_actor.connection._consumer_tag[old_queue])
    assert not await amqp_actor.connection.is_healthy()

    await wait_until(lambda: amqp_actor.commands_queue is not old_queue)
    await assert_ping(amqp_client)


async def test_reconnect_channel_closed(amqp_actor, amqp_client):
    old_queue = amqp_actor.commands_queue

    await amqp_actor.connection.channel.close()
    assert amqp_actor.is_connected() is False

    await wait_until(lambda: amqp_actor.commands_queue is not old_queue)
    await assert_ping(amqp_client)


async def test_reconnect_retries(amqp_actor, amqp_client, mocker):
    old_queue = amqp_actor.commands_queue

    connect = mocker.patch.object(
        amqp_actor.connection,
        "connect",
        side_effect=ConnectionError("broker is down"),
    )

    await amqp_actor.connection.connection.close()
    await wait_until(lambda: connect.call_count >= 2)
    assert amqp_actor.is_connected() is False
    assert not amqp_actor._monitor_connection_task.done()

    mocker.stop(connect)
    await wait_until(lambda: amqp_actor.commands_queue is not old_queue)
    await assert_ping(amqp_client)


async def test_reconnect_manual(amqp_actor, amqp_client):
    old_connection = amqp_actor.connection.connection
    timed_commands_task = amqp_actor.timed_commands._task

    await amqp_actor.reconnect()

    assert old_connection.is_closed
    assert amqp_actor.connection.connection is not old_connection
    assert amqp_actor.timed_commands._task is timed_commands_task
    await assert_ping(amqp_client)


async def test_reconnect_concurrent(amqp_actor, amqp_client, mocker):
    # For example, a manual reconnection while the monitor is also reconnecting.
    old_connection = amqp_actor.connection.connection
    connect = mocker.spy(amqp_actor.connection, "connect")

    await asyncio.gather(amqp_actor.reconnect(), amqp_actor.reconnect())

    # The second call waits for the first one and does not reconnect again.
    assert connect.call_count == 1
    assert amqp_actor.connection.connection is not old_connection
    assert len(amqp_actor.connection.queues) == 2
    await assert_ping(amqp_client)


@pytest.mark.parametrize(
    "error",
    [
        aiormq.exceptions.ChannelLockedResource("RESOURCE_LOCKED"),
        aiormq.exceptions.ChannelNotFoundEntity("NOT_FOUND - no exchange"),
    ],
)
async def test_reconnect_transient_error(amqp_actor, amqp_client, mocker, error):
    declare_queue = aio_pika.RobustChannel.declare_queue
    n_calls = 0

    async def fail_once(*args, **kwargs):
        nonlocal n_calls
        n_calls += 1
        if n_calls == 2:
            raise error
        return await declare_queue(*args, **kwargs)

    mocker.patch.object(aio_pika.RobustChannel, "declare_queue", fail_once)

    await amqp_actor.reconnect()

    # Two queues in each of the two attempts, and in the final replacement.
    assert n_calls == 6
    assert len(amqp_actor.connection.queues) == 2
    await assert_ping(amqp_client)


async def test_reconnect_deletes_queues(amqp_actor, amqp_client, mocker):
    # The queues must be gone before we close the connection. Otherwise the broker
    # deletes them in the background, and may remove the bindings of the new ones.
    listener = amqp_actor.connection
    names = [queue.name for queue in listener.queues]
    close = listener._close
    existing = []

    async def check_and_close(*args, **kwargs):
        for name in names:
            channel = await listener.connection.transport.connection.channel()
            try:
                await channel.queue_declare(name, passive=True)
                existing.append(name)
            except aiormq.exceptions.ChannelNotFoundEntity:
                pass
        await close(*args, **kwargs)

    mocker.patch.object(listener, "_close", check_and_close)
    await amqp_actor.reconnect()

    assert len(names) == 2
    assert existing == []
    await assert_ping(amqp_client)


async def test_reconnect_delete_queues_fails(amqp_actor, amqp_client, mocker):
    mocker.patch.object(aiormq.Channel, "queue_delete", side_effect=RuntimeError)

    await amqp_actor.reconnect()
    await assert_ping(amqp_client)


async def test_reconnect_queue_always_locked(amqp_actor, mocker):
    mocker.patch.object(
        aio_pika.RobustChannel,
        "declare_queue",
        side_effect=aiormq.exceptions.ChannelLockedResource("RESOURCE_LOCKED"),
    )

    with pytest.raises(CluError, match="another instance"):
        await amqp_actor.connection.reconnect(max_attempts=2)


async def test_stop_lost_cancellation(rabbitmq, mocker):
    client = await AMQPClient(name="lost_cancel", port=rabbitmq.url.port).start()
    checking = asyncio.Event()

    async def is_healthy():
        # Simulates aiormq replacing the CancelledError with a different error.
        checking.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            pass
        return False

    mocker.patch.object(client.connection, "is_healthy", is_healthy)
    reconnect = mocker.patch.object(client.connection, "reconnect")
    await asyncio.wait_for(checking.wait(), 5)

    monitor_task = client._monitor_connection_task
    await asyncio.wait([asyncio.create_task(client.stop())], timeout=5)

    assert monitor_task.done()
    assert client._monitor_connection_task is None
    assert client.is_connected() is False
    reconnect.assert_not_called()


async def test_no_monitoring(rabbitmq):
    client = AMQPClient(name="no_monitor", port=rabbitmq.url.port)
    await client.start(monitor_connection=False)
    assert client._monitor_connection_task is None

    run_forever = asyncio.create_task(client.run_forever())
    assert client.connection.connection
    await client.connection.connection.close()

    await asyncio.wait_for(run_forever, 3)
    assert client.is_connected() is False

    await client.stop()


async def test_listener_reconnect_not_connected():
    with pytest.raises(CluError):
        await TopicListener().reconnect()


async def test_send_command_not_started():
    client = AMQPClient(name="not_started")

    with pytest.warns(CluWarning, match="Exchange is not ready"):
        await client.send_command("amqp_actor", "ping", await_command=False)


async def test_broker_restart(own_rabbitmq_proc):
    port = own_rabbitmq_proc.port

    actor = await AMQPActor(name="amqp_actor", port=port).start()
    client = await AMQPClient(name="amqp_client", port=port).start()

    try:
        for item in (actor, client):
            item.connection.connection.reconnect_interval = 0.2

        await assert_ping(client)

        await asyncio.to_thread(own_rabbitmq_proc.stop)
        await wait_until(lambda: not actor.is_connected() and not client.is_connected())

        await asyncio.to_thread(own_rabbitmq_proc.start)
        await wait_until(
            lambda: actor.is_connected() and client.is_connected(),
            timeout=30,
        )

        # The channel is open before the queues are restored.
        for item in (actor, client):
            for _ in range(50):
                if await item.connection.is_healthy():
                    break
                await asyncio.sleep(0.1)

        await assert_ping(client)

        # Stopping with the broker down must not block.
        await asyncio.to_thread(own_rabbitmq_proc.stop)
        await wait_until(lambda: not actor.is_connected() and not client.is_connected())
    finally:
        await asyncio.wait_for(asyncio.gather(client.stop(), actor.stop()), 15)
