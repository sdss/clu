#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-23
# @Filename: test_amqp_keys.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import json
import warnings

from typing import TYPE_CHECKING

import aio_pika
import pytest

from clu import AMQPActor, AMQPClient
from clu.exceptions import CluWarning
from clu.model import ModelSet


if TYPE_CHECKING:
    from clu.command import Command


KEYWORDS = [f"key{ii}" for ii in range(12)]
VALUES = {keyword: ii for ii, keyword in enumerate(KEYWORDS)}


class KeysActor(AMQPActor):
    """A fake ``keys`` consumer that replies with the keywords of other actors."""

    def __init__(self, *args, mode: str = "reply", **kwargs):
        super().__init__(*args, **kwargs)

        self.mode = mode
        self.received: list[Command] = []

    def parse_command(self, command: Command):
        self.received.append(command)

        if self.mode == "fail":
            command.fail("actor is not connected")
        elif self.mode == "reply":
            return asyncio.create_task(self.get_for(command))

    async def get_for(self, command: Command):
        actor, *keys = command.body.removeprefix("getFor=").split()

        # As the Tron keys actor does, the keywords are sent as if by the actor.
        assert self.connection.exchange
        await self.connection.exchange.publish(
            aio_pika.Message(
                json.dumps({k: VALUES[k] for k in keys if k in VALUES}).encode(),
                headers={
                    "message_code": "i",
                    "command_id": command.command_id,
                    "commander_id": command.commander_id,
                    "sender": actor,
                    "internal": command.internal,
                },
                correlation_id=str(command.command_id),
            ),
            routing_key=f"reply.{command.commander_id}",
        )

        command.finish()


@pytest.fixture
async def keyed_actor(rabbitmq):
    schema = {
        "type": "object",
        "properties": {keyword: {"type": "integer"} for keyword in KEYWORDS},
    }

    actor = AMQPActor(name="keyed_actor", schema=schema, port=rabbitmq.url.port)
    await actor.start()

    yield actor

    await actor.stop()


@pytest.fixture
async def start_keys(rabbitmq):
    actors: list[KeysActor] = []

    async def _start_keys(mode: str = "reply"):
        actor = KeysActor(name="keys", mode=mode, port=rabbitmq.url.port)
        await actor.start()
        actors.append(actor)
        return actor

    yield _start_keys

    for actor in actors:
        await actor.stop()


@pytest.fixture
async def start_client(rabbitmq):
    clients: list[AMQPClient] = []

    async def _start_client(**kwargs):
        kwargs.setdefault("models", ["keyed_actor"])
        client = AMQPClient(name="keys_client", port=rabbitmq.url.port, **kwargs)
        clients.append(client)
        return await client.start()

    yield _start_client

    for client in clients:
        await client.stop()


async def test_load_model_values(keyed_actor, start_keys, start_client):
    keys = await start_keys()
    client = await start_client(load_model_values=True)

    model = client.models["keyed_actor"]
    assert {keyword: model[keyword].value for keyword in KEYWORDS} == VALUES

    requested = [command.body.split()[1:] for command in keys.received]
    assert sorted(map(len, requested)) == [3, 10]  # 12 keywords and version.
    assert sorted(sum(requested, [])) == sorted(KEYWORDS + ["version"])
    assert all(command.internal for command in keys.received)
    assert len({command.command_id for command in keys.received}) == 2


async def test_load_model_values_off_by_default(keyed_actor, start_keys, start_client):
    keys = await start_keys()
    client = await start_client()

    assert keys.received == []
    assert client.models["keyed_actor"]["key1"].value is None


@pytest.mark.parametrize("mode", [None, "fail", "silent"])
async def test_load_model_values_fails(
    mode,
    keyed_actor,
    start_keys,
    start_client,
    monkeypatch,
):
    monkeypatch.setattr(ModelSet, "values_timeout", 0.5)

    if mode is not None:  # Otherwise there is no keys consumer.
        await start_keys(mode)

    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always", CluWarning)
        client = await start_client(load_model_values=True)

    assert any("Cannot load values" in str(ww.message) for ww in record)
    assert client.models["keyed_actor"]["key1"].value is None
    assert not [cmd for cmd in client.running_commands.values() if not cmd.done()]


async def test_load_model_values_actor(keyed_actor, start_keys, rabbitmq):
    await start_keys()

    actor = AMQPActor.from_config(
        {
            "name": "monitor_actor",
            "port": rabbitmq.url.port,
            "models": ["keyed_actor"],
            "load_model_values": True,
        }
    )
    await actor.start()

    assert actor.models["keyed_actor"]["key11"].value == 11

    await actor.stop()
