#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2026-12-23
# @Filename: test_rabbitmq.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

from .rabbitmq import clear_rabbitmq


async def test_clear_rabbitmq_deletes_queues(rabbitmq, rabbitmq_proc):
    channel = await rabbitmq.channel()
    await channel.declare_queue("leftover_queue", durable=True)
    assert "leftover_queue" in rabbitmq_proc.list_queues()

    await clear_rabbitmq(rabbitmq_proc, rabbitmq)

    assert "leftover_queue" not in rabbitmq_proc.list_queues()
