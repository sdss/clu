#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2020-08-04
# @Filename: test_tools.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

import asyncio
import json
import logging
import warnings
from unittest import mock

import pytest

from clu import ActorHandler, CluWarning
from clu.tools import (
    MAX_COMMAND_HEADER,
    CallbackMixIn,
    CommandStatus,
    StatusMixIn,
    archive_headers,
    as_complete_failer,
    format_value,
    get_event_loop,
    run_isolated,
)


@pytest.fixture
def callback_object():
    class TestClass(CallbackMixIn):
        pass

    yield TestClass()


@pytest.mark.asyncio
async def test_callback_mixin(callback_object):
    results = []

    def callback_func(value):
        results.append(value)

    assert isinstance(callback_object, CallbackMixIn)

    callback_object.register_callback(callback_func)
    assert callback_func in callback_object._callbacks

    callback_object.notify(42)

    # Await to give the event loop time to get to the callback.
    await asyncio.sleep(0.01)

    assert results == [42]

    callback_object.remove_callback(callback_func)
    assert callback_func not in callback_object._callbacks


@pytest.mark.asyncio
async def test_callback_coro(callback_object):
    results = []

    async def callback_func(value):
        results.append(value)

    callback_object.register_callback(callback_func)
    assert callback_func in callback_object._callbacks

    callback_object.notify(42)

    await asyncio.sleep(0.01)

    assert results == [42]
    assert len(callback_object._running) == 0


@pytest.mark.asyncio
async def test_callback_stop(callback_object):
    results = []

    async def callback_func(value):
        await asyncio.sleep(10)
        results.append(value)

    callback_object.register_callback(callback_func)
    callback_object.notify(42)

    await asyncio.sleep(0.01)
    await callback_object.stop_callbacks()

    assert results == []
    assert len(callback_object._running) == 0


def test_callback_none(callback_object):
    results = []

    def callback_func(value):
        results.append(value)

    callback_object._callbacks = None
    callback_object.notify(42)

    assert results == []


@pytest.mark.parametrize(
    "level", (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR)
)
@pytest.mark.asyncio
async def test_actorhandler(json_client, json_actor, level):
    json_actor.log.addHandler(ActorHandler(json_actor, level=logging.DEBUG))

    json_actor.log.log(level, "This is a log message.")

    msg_code = {
        logging.DEBUG: "d",
        logging.INFO: "i",
        logging.WARNING: "w",
        logging.ERROR: "e",
    }

    data = await json_client.reader.readline()
    data_json = json.loads(data.decode())
    assert data_json["header"]["message_code"] == msg_code[level]
    assert data_json["header"]["sender"] == "json_actor"
    assert data_json["data"] == {"text": "This is a log message."}


def test_actorhandler_exc_info_false(mocker):
    actor = mocker.MagicMock()
    handler = ActorHandler(actor)

    # logging sets exc_info=False in the record when called with exc_info=False.
    record = logging.LogRecord("test", logging.ERROR, "", 1, "An error", (), None)
    record.exc_info = False
    handler.emit(record)

    actor.write.assert_called_once_with("e", message={"text": "An error"})


def test_actorhandler_exc_info(mocker):
    actor = mocker.MagicMock()
    handler = ActorHandler(actor)

    error = ValueError("bad value")
    exc_info = (ValueError, error, None)
    record = logging.LogRecord("test", logging.ERROR, "", 1, "An error", (), exc_info)
    handler.emit(record)

    assert actor.write.call_args_list == [
        mocker.call("e", message={"text": "An error"}),
        mocker.call("e", message={"text": "ValueError: bad value"}),
    ]


@pytest.mark.asyncio
async def test_actorhandler_warning(json_client, json_actor):
    handler = ActorHandler(
        json_actor, level=logging.WARNING, filter_warnings=[CluWarning]
    )
    json_actor.log.addHandler(handler)
    json_actor.log.warnings_logger.addHandler(handler)

    with pytest.raises(asyncio.TimeoutError):
        warnings.warn("A deprecation warning", DeprecationWarning)
        data = await asyncio.wait_for(json_client.reader.read(100), timeout=0.01)

    warnings.warn("A CLU warning", CluWarning)

    data = await asyncio.wait_for(json_client.reader.readline(), timeout=0.01)
    data_json = json.loads(data.decode())
    assert data_json["header"]["message_code"] == "w"
    assert data_json["header"]["sender"] == "json_actor"
    assert data_json["data"] == {"text": "A CLU warning (CluWarning)"}


@pytest.mark.parametrize(
    "value,formatted",
    [
        (True, "T"),
        (False, "F"),
        ("string", "string"),
        ('"string"', '"string"'),
        ("A string", '"A string"'),
        ("'A string'", "'A string'"),
        ('"A string"', '"A string"'),
        (5, "5"),
        ([1, 2, "A string", False], '1,2,"A string",F'),
    ],
)
def test_format_value(value, formatted):
    assert format_value(value) == formatted


@pytest.mark.asyncio
class TestStatusMixIn:
    async def test_callback_call_now(self, mocker):
        callback = mocker.MagicMock()

        StatusMixIn(
            CommandStatus,
            CommandStatus.READY,
            callback_func=callback,
            call_now=True,
        )

        await asyncio.sleep(0.01)

        callback.assert_called_once()

    async def test_callback(self, mocker):
        callback = mocker.MagicMock()

        s = StatusMixIn(CommandStatus, CommandStatus.READY, callback_func=callback)

        s.status = CommandStatus.RUNNING

        await asyncio.sleep(0.01)

        callback.assert_called_once()

    async def test_callback_list(self, mocker):
        callback = [mocker.MagicMock(), mocker.MagicMock()]

        s = StatusMixIn(CommandStatus, CommandStatus.READY, callback_func=callback)

        s.status = CommandStatus.RUNNING

        await asyncio.sleep(0.01)

        callback[0].assert_called_once()
        callback[1].assert_called_once()

    async def test_callback_tuple(self, mocker):
        callback = (mocker.MagicMock(), mocker.MagicMock())

        s = StatusMixIn(CommandStatus, CommandStatus.READY, callback_func=callback)

        s.status = CommandStatus.READY  # This should not trigger callbacks
        s.status = CommandStatus.RUNNING

        await asyncio.sleep(0.01)

        callback[0].assert_called_once()
        callback[1].assert_called_once()

    async def test_no_callback(self, mocker):
        s = StatusMixIn(CommandStatus, CommandStatus.READY)

        s.status = CommandStatus.READY
        assert s.status == CommandStatus.READY

        s.status = CommandStatus.RUNNING
        assert s.status == CommandStatus.RUNNING

    async def test_wait_for_status(self):
        def set_status(mixin, status):
            mixin.status = status

        s = StatusMixIn(CommandStatus, CommandStatus.READY)

        get_event_loop().call_later(0.01, set_status, s, CommandStatus.DONE)

        await s.wait_for_status(CommandStatus.DONE)

        assert s.status == CommandStatus.DONE
        assert s.watcher is None

    async def test_wait_for_status_same(self):
        s = StatusMixIn(CommandStatus, CommandStatus.READY)

        await s.wait_for_status(CommandStatus.READY)

        assert s.status == CommandStatus.READY
        assert s.watcher is None


class TestCommandStatus:
    CS = CommandStatus

    def test_command_status_done(self):
        assert self.CS.DONE.is_done
        assert self.CS.CANCELLED.is_done
        assert self.CS.FAILED.is_done

    def test_command_status_did_fail(self):
        assert self.CS.CANCELLED.did_fail
        assert self.CS.FAILED.did_fail

    def test_command_status_succeeded(self):
        assert self.CS.DONE.did_succeed

    def test_command_status_active(self):
        assert self.CS.CANCELLING.is_active
        assert self.CS.RUNNING.is_active
        assert self.CS.FAILING.is_active

    def test_command_status_failing(self):
        assert self.CS.FAILING.is_failing
        assert self.CS.CANCELLING.is_failing

    def test_is_combination(self):
        assert self.CS.DONE.is_combination is False

        comb_bit = self.CS.DONE | self.CS.RUNNING
        assert comb_bit.is_combination is True
        assert len(comb_bit.active_bits) == 2

    @pytest.mark.parametrize(
        "code,status",
        [
            (":", CommandStatus.DONE),
            ("f", CommandStatus.FAILED),
            ("e", CommandStatus.RUNNING),
            ("!", CommandStatus.FAILED),
            (">", CommandStatus.RUNNING),
        ],
    )
    def test_code_to_status(self, code, status):
        assert self.CS.code_to_status(code) == status


@pytest.mark.asyncio
class TestAsCompleteFailer:
    async def f(self):
        return True

    async def raise_error(self):
        raise ValueError("error!")

    async def test_basic(self):
        result, error = await as_complete_failer([self.f(), self.f()])

        assert result
        assert error is None

    async def test_raises(self):
        result, error = await as_complete_failer([self.f(), self.raise_error()])

        assert result is False
        assert error == "error!"

    async def test_on_error_callback(self):
        cb = mock.MagicMock()
        await as_complete_failer(self.raise_error(), on_fail_callback=cb)

        cb.assert_called_once()

    async def test_on_error_callback_coro(self):
        cb = mock.AsyncMock()
        await as_complete_failer(self.raise_error(), on_fail_callback=cb)

        cb.assert_called_once()


async def test_run_isolated():
    async def add(a, b):
        return a + b

    assert await run_isolated(add(1, 2)) == 3


async def test_run_isolated_raises():
    async def fail():
        raise ValueError("bad value")

    with pytest.raises(ValueError, match="bad value"):
        await run_isolated(fail())


async def test_run_isolated_inner_cancelled():
    async def fail():
        raise asyncio.CancelledError()

    with pytest.raises(ConnectionError):
        await run_isolated(fail())


async def test_run_isolated_timeout():
    with pytest.raises(asyncio.TimeoutError):
        await run_isolated(asyncio.sleep(10), timeout=0.01)


async def test_run_isolated_outer_cancelled():
    inner_cancelled = False

    async def wait():
        nonlocal inner_cancelled
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            inner_cancelled = True
            raise

    task = asyncio.create_task(run_isolated(wait()))
    await asyncio.sleep(0.01)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert inner_cancelled


def test_archive_headers():
    headers = {"x-stream-filter-value": "my_actor"}
    assert archive_headers("my_actor") == headers
    assert archive_headers("my_actor", "") == headers
    assert archive_headers("my_actor", "ping") == {**headers, "command_string": "ping"}


def test_archive_headers_truncates_command():
    # The last character needs two bytes and only one fits.
    command_string = "x" * (MAX_COMMAND_HEADER - 1) + "é"
    headers = archive_headers("my_actor", command_string)

    assert headers["command_string"] == "x" * (MAX_COMMAND_HEADER - 1)
