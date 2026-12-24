#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2020-08-26
# @Filename: conftest.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

import asyncio
import os
import pathlib

import pytest

from clu import AMQPActor, AMQPClient, JSONActor
from clu.protocol import open_connection

from .rabbitmq import get_rabbitmq_client_fixture, get_rabbitmq_proc_fixture


DATA_DIR = pathlib.Path(os.path.dirname(__file__)) / "data"


rabbitmq_proc = get_rabbitmq_proc_fixture()
rabbitmq = get_rabbitmq_client_fixture("rabbitmq_proc")


@pytest.fixture
async def amqp_actor(rabbitmq):
    port = rabbitmq.url.port

    actor = AMQPActor(name="amqp_actor", schema=DATA_DIR / "schema.json", port=port)
    await actor.start()

    yield actor

    await actor.stop()


@pytest.fixture
async def amqp_client(rabbitmq, amqp_actor):
    port = rabbitmq.url.port

    client = AMQPClient(name="amqp_client", models=["amqp_actor"], port=port)
    await client.start()

    yield client

    await client.stop()


@pytest.fixture
async def json_actor(unused_tcp_port_factory, tmpdir):
    actor = JSONActor(
        "json_actor",
        host="localhost",
        port=unused_tcp_port_factory(),
        log_dir=tmpdir,
        schema=DATA_DIR / "schema.json",
        store=True,
    )

    await actor.start()
    await asyncio.sleep(0.01)

    yield actor

    await actor.stop()


@pytest.fixture
async def json_client(json_actor):
    client = await open_connection(json_actor.host, json_actor.port)
    # Attach the actor so that tests can access it.
    client.actor = json_actor  # ty: ignore[missing-attribute]

    yield client

    client.close()
