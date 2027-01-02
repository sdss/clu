#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2020-07-30
# @Filename: client.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import uuid
import warnings
from copy import deepcopy

from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Union

import aio_pika as apika

from sdsstools import cancel_task
from sdsstools.logger import SDSSLogger

from clu.base import BaseClient, Reply
from clu.command import Command
from clu.exceptions import CluWarning
from clu.model import ModelSet
from clu.protocol import TopicListener
from clu.tools import CommandStatus, archive_headers, get_event_loop, run_isolated


if TYPE_CHECKING:
    from aio_pika.abc import HeadersType


__all__ = ["AMQPClient", "AMQPReply"]


PathLike = Union[str, pathlib.Path]
ReplyCallbackType = Callable[["AMQPReply"], Union[None, Awaitable[None]]]


class AMQPReply(object):
    """Wrapper for an `~aio_pika.IncomingMessage` that expands and decodes it.

    Parameters
    ----------
    message
        The message that contains the reply.
    log
        A message logger.

    Attributes
    ----------
    is_valid
        Whether the message is valid and correctly parsed.
    body
        The body of the message, as a JSON dictionary.
    info
        The info dictionary.
    headers
        The headers of the message, decoded if they are bytes.
    message_code
        The message code.
    internal
        Whether this reply was marked internal.
    sender
        The name of the actor that sends the reply.
    command_id
        The command ID.
    """

    def __init__(
        self,
        message: apika.abc.AbstractIncomingMessage,
        log: Optional[logging.Logger] = None,
    ):
        self.command_id: str | None = None
        self.message_code: str = ""
        self.body = {}

        self.message = message
        self._log = log

        self.is_valid = True
        self.info = message.info()

        self.headers = dict(self.info.get("headers", {}))

        self.message_code = str(self.headers.get("message_code", ""))
        if self.message_code == "":
            self.is_valid = False
            if self._log:
                self._log.warning(f"received message without message_code: {message}")
            return

        self.internal = bool(self.headers.get("internal", False))

        self.sender = self.headers.get("sender", None)
        if self.sender is None and self._log:
            self._log.warning(f"received message without sender: {message}")

        self.command_id = message.correlation_id

        command_id_header = self.headers.get("command_id", None)
        if command_id_header and command_id_header != self.command_id:
            if self._log:
                self._log.error(
                    f"mismatch between message "
                    f"correlation_id={self.command_id} "
                    f"and header command_id={command_id_header} "
                    f"in message {message}"
                )
            self.is_valid = False
            return

        self.body = json.loads(self.message.body)


class AMQPClient(BaseClient):
    """Defines a new client based on the AMQP standard.

    To start a new client first instantiate the class and then run `.start` as
    a coroutine. Note that `.start` does not block so you will need to use
    asyncio's ``run_forever`` or a similar system ::

        >>> loop = asyncio.get_event_loop()
        >>> client = await AMQPClient('my_client', host='localhost').start()
        >>> loop.run_forever()

    Parameters
    ----------
    name
        The name of the client.
    url
        RFC3986 formatted broker address. When used, the other connection
        keyword arguments are ignored.
    user
        The user to connect to the AMQP broker. Defaults to ``guest``.
    password
        The password for the user. Defaults to ``guest``.
    host
        The host where the AMQP message broker runs. Defaults to ``localhost``.
    virtualhost
         Virtualhost parameter. ``'/'`` by default.
    port
        The port on which the AMQP broker is running. Defaults to 5672.
    ssl
        Whether to use TLS/SSL connection.
    version
        The version of the client.
    log_dir
        The directory where to store the logs. Defaults to
        ``$HOME/logs/<name>`` where ``<name>`` is the name of the actor.
    log
        A `~logging.Logger` instance to be used for logging instead of
        creating a new one.
    parser
        A click command parser that is a subclass of `~clu.parsers.click.CluGroup`.
        If `None`, the active parser will be used.
    models
        A list of actor models whose schemas will be monitored.
    load_model_values
        If `True`, after loading each model schema asks the ``keys`` consumer for
        the current values of its keywords. See `.ModelSet`.
    """

    __EXCHANGE_NAME__ = "sdss_exchange"

    #: Seconds between checks of the connection to the broker.
    MONITOR_INTERVAL: float = 5.0

    def __init__(
        self,
        name: str | None = None,
        url: Optional[str] = None,
        user: str = "guest",
        password: str = "guest",
        host: str = "localhost",
        port: int = 5672,
        virtualhost: str = "/",
        ssl: bool = False,
        version: Optional[str] = None,
        log_dir: Optional[PathLike] = None,
        log: Optional[SDSSLogger] = None,
        models: List[str] = [],
        load_model_values: bool = False,
        **kwargs,
    ):
        if name is None:
            name = "amqp-client-" + str(uuid.uuid4()).split("-")[-1]

        super().__init__(
            name,
            version=version,
            log_dir=log_dir,
            log=log,
            **kwargs,
        )

        self.replies_queue = None

        # Creates the connection to the AMQP broker
        self.connection = TopicListener(
            url=url,
            user=user,
            password=password,
            host=host,
            port=port,
            ssl=ssl,
            virtualhost=virtualhost,
        )
        self._monitor_connection_task: Optional[asyncio.Task] = None
        self._stopped: bool = False
        self._reconnecting: bool = False

        #: dict: External commands currently running.
        self.running_commands: Dict[str, Command] = {}

        self.models = ModelSet(
            self,
            actors=models,
            raise_exception=False,
            load_values=load_model_values,
        )

        self._callbacks: list[ReplyCallbackType] = []

    def __repr__(self):
        if self.connection.connection is None:
            url = "disconnected"
        else:
            assert isinstance(self.connection.connection, apika.Connection)
            url = str(self.connection.connection.url)

        return f"<{str(self)} (name={self.name!r}, {url})>"

    async def start(
        self,
        exchange_name: str = __EXCHANGE_NAME__,
        monitor_connection: bool = True,
    ):
        """Starts the connection to the AMQP broker.

        Parameters
        ----------
        exchange_name
            The name of the exchange to connect to.
        monitor_connection
            Whether to monitor the connection to the message broker and recreate it
            if it is closed or the client stops receiving messages.

        """

        loop = get_event_loop()
        asyncio.set_event_loop(loop)

        self.set_loop_exception_handler()

        # Starts the connection and creates the exchange
        await self.connection.connect(exchange_name)

        # Binds the replies queue.
        self.replies_queue = await self.connection.add_queue(
            f"{self.name}_replies",
            callback=self.handle_reply,
            bindings=["reply.#"],
        )

        if self.connection.connection:
            assert isinstance(self.connection.connection, apika.Connection)
            url = self.connection.connection.url
        else:
            url = "???"

        self.log.debug(f"Replies queue {self.replies_queue.name!r} bound to {url!s}")

        # Initialises the models.
        await self.models.load_schemas()

        await self._stop_monitor()
        self._stopped = False

        if monitor_connection:
            self._monitor_connection_task = asyncio.create_task(
                self._monitor_connection()
            )

        return self

    async def stop(self):
        """Cancels queues and closes the connection."""

        # Stop monitoring first. Otherwise it could reconnect while we are closing.
        await self._stop_monitor()

        await self.connection.stop()

    async def _stop_monitor(self):
        """Stops monitoring the connection."""

        # The cancellation can get lost if it happens while waiting for the broker,
        # because aiormq may raise a different exception. The flag makes sure that
        # the monitor exits also in that case.
        self._stopped = True

        await cancel_task(self._monitor_connection_task)
        self._monitor_connection_task = None

    async def reconnect(self):
        """Replaces the connection to the AMQP broker and restores the queues.

        This does not call `.start`, which may be overridden to execute code that
        must run only once. Models and timed commands are not affected.

        """

        self._reconnecting = True
        try:
            await self.connection.reconnect()
            self._update_queues()
        finally:
            self._reconnecting = False

    def _update_queues(self):
        """Updates the references to the queues after a reconnection."""

        self.replies_queue = self._get_queue(f"{self.name}_replies")

    def _get_queue(self, name: str):
        """Returns the queue with a given name."""

        return next(queue for queue in self.connection.queues if queue.name == name)

    def is_connected(self) -> bool:
        """Is the client connected to the exchange?"""

        return self.connection.is_connected()

    async def _monitor_connection(self):
        """Monitors the connection to the AMQP broker and recreates it if needed.

        ``aio_pika`` already tries to recover the connection when the link to the
        broker drops. Here we deal with the cases that it does not handle: the
        connection has been closed for good, or it is open but the channel or the
        queues are gone, in which case we would not receive any messages.

        """

        n_failed = 0

        while not self._stopped:
            await asyncio.sleep(self.MONITOR_INTERVAL)

            if self._reconnecting:
                continue

            try:
                connection = self.connection.connection
                is_closed = connection is None or connection.is_closed

                if connection and not is_closed and not connection.connected.is_set():
                    # Link is down and aio_pika is trying to reconnect.
                    n_failed = 0
                    continue

                if await self.connection.is_healthy():
                    n_failed = 0
                    continue

                if self._stopped:
                    break

                # Unless the connection is closed, require two consecutive failures
                # since aio_pika may still be restoring the channel and queues.
                n_failed += 1
                if not is_closed and n_failed < 2:
                    continue

                self.log.warning("AMQP connection lost. Reconnecting.")
                await run_isolated(self.reconnect())
                self.log.info("AMQP connection restored.")
                n_failed = 0

            except Exception as err:
                # Never let the monitor die. Try again in the next iteration.
                self.log.warning(f"Failed reconnecting to the AMQP broker: {err!r}")

    async def run_forever(self):
        """Runs the event loop until the client is stopped.

        If the connection is not being monitored, also returns if it is closed.

        """

        assert self.connection.connection

        while not self._stopped:
            if self._monitor_connection_task is None:
                connection = self.connection.connection
                if connection is None or connection.is_closed:
                    break
            await asyncio.sleep(1)

    async def __aenter__(self):
        """Starts the client inside a context manager."""

        try:
            if not self.is_connected():
                await self.start()
        except Exception:
            await self.stop()

    async def __aexit__(self, *_):
        """Exits the context manager."""

        await self.stop()

    async def handle_reply(
        self,
        message: apika.abc.AbstractIncomingMessage,
    ) -> AMQPReply:
        """Handles a reply received from the exchange.

        Creates a new instance of `.AMQPReply` from the ``message``. If the
        reply is valid it updates any running command.

        Parameters
        ----------
        message
            The message received.

        Returns
        -------
        reply
            The `.AMQPReply` object created from the message.
        """

        reply = AMQPReply(message, log=self.log)
        await reply.message.ack()

        if not reply.is_valid:
            self.log.error("Invalid message received.")
            return reply

        # Update the models
        if self.models and reply.sender in self.models:
            self.models[reply.sender].update_model(reply.body)

        # If the command is running we check if the message code indicates
        # the command is done and, if so, sets the result in the Future.
        # Also, add the reply to the command list of replies.
        if reply.command_id and reply.command_id in self.running_commands:
            command = self.running_commands[reply.command_id]
            command.replies.append(
                Reply(
                    message=reply.body,
                    message_code=reply.message_code,
                    command=command,
                    internal=reply.internal,
                    validated=True,
                )
            )
            if command._reply_callback is not None:
                command._reply_callback(reply)
            status = CommandStatus.code_to_status(reply.message_code)
            if command.status != status:
                command.set_status(status)
            if status.is_done:
                if not command.done():
                    command.set_result(command)
                    del self.running_commands[reply.command_id]

        # Handle reply callbacks.
        for cb in self._callbacks:
            if asyncio.iscoroutinefunction(cb):
                asyncio.create_task(cb(reply))
            else:
                cb(reply)

        return reply

    async def send_command(
        self,
        consumer: str,
        command_string: str,
        *args,
        command_id: str | None = None,
        internal: bool = False,
        command: Optional[Command] = None,
        await_command: bool = True,
        **command_kwargs,
    ):
        """Commands another actor over its RCP queue.

        Parameters
        ----------
        consumer
            The actor we are commanding.
        command_string
            The command string that will be parsed by the remote actor.
        args
            Arguments to concatenate to the command string.
        command_id
            The command ID associated with this command. If empty, an unique
            identifier will be attached, also when ``command`` is passed.
        internal
            Whether to mark the command as internal, in which case replies will
            also be considered internal.
        command
            The `.Command` that initiated the new command. Only relevant for
            actors. The new command gets its commander ID and ``internal`` flag
            from it, but not its command ID.
        await_command
            If `True`, awaits the command until it finishes.
        command_kwargs
            Additional keyword arguments to pass to the command.

        Examples
        --------
        These two are equivalent ::

            >>> client.send_command('my_actor', 'do_something --now')
            >>> client.send_command('my_actor', 'do_something', '--now')

        """

        # Each command needs its own ID, even if it's issued by another command,
        # since that is how we match the replies.
        command_id = command_id or str(uuid.uuid4())
        parent_command_id = command.command_id if command else None

        if len(args) > 0:
            command_string += " " + " ".join(map(str, args))

        if command and isinstance(command.commander_id, str):
            commander_id = command.commander_id + f".{consumer}"
        else:
            commander_id = f"{self.name}.{consumer}"

        internal = command.internal if command else internal

        if "callback" in command_kwargs:
            warnings.warn(
                "The 'callback' argument is deprecated and will be "
                "removed in a future version. Please use 'reply_callback' instead.",
                DeprecationWarning,
            )
            callback = command_kwargs.pop("callback")
            if "reply_callback" not in command_kwargs:
                command_kwargs["reply_callback"] = callback

        # Creates and registers a command.
        command = Command(
            command_string=command_string,
            command_id=command_id,
            commander_id=commander_id,
            consumer_id=consumer,
            internal=internal,
            actor=None,
            **command_kwargs,
        )

        self.running_commands[command_id] = command

        headers = {
            "command_id": command_id,
            "commander_id": commander_id,
            "internal": internal,
            "write_to_log": command_kwargs.get("write_to_log", True),
        }

        if parent_command_id:
            headers["parent_command_id"] = str(parent_command_id)

        message_body = {"command_string": command_string}

        await self._publish_message(
            consumer,
            headers=headers,
            body=message_body,
            correlation_id=command_id,
        )

        if await_command:
            await command

        return command

    async def _publish_message(
        self,
        consumer: str,
        headers: HeadersType = {},
        body: dict[str, Any] = {},
        correlation_id: str | None = None,
    ):
        """Publishes a message to an exchange."""

        if self.connection.exchange is None:
            warnings.warn(
                f"Exchange is not ready to output message: {body}",
                CluWarning,
            )
            return

        assert self.replies_queue

        # The routing key has the topic command and the name of the commanded actor.
        routing_key = f"command.{consumer}"

        try:
            await self.connection.exchange.publish(
                apika.Message(
                    json.dumps(body).encode(),
                    content_type="text/json",
                    headers=headers,
                    correlation_id=correlation_id,
                    reply_to=self.replies_queue.name,
                ),
                routing_key=routing_key,
            )
        except (apika.exceptions.DeliveryError, apika.exceptions.PublishError):
            # The consumer (actor) did not reply. This usually means that the actor
            # is not connected. We fake a reply from that actor saying so. That will
            # be received by handle_reply which will fail the current command.
            error_msg = dict(error=f"Failed routing message to consumer {consumer!r}.")
            headers.update({"message_code": "f", "sender": consumer})
            headers.update(archive_headers(consumer, body.get("command_string")))
            await self.connection.exchange.publish(
                apika.Message(
                    json.dumps(error_msg).encode(),
                    content_type="text/json",
                    headers=headers,
                    correlation_id=correlation_id,
                ),
                routing_key=f"reply.{self.name}",
            )

    async def send_task(
        self,
        consumer: str,
        task_name: str,
        payload: dict[str, Any] = {},
        **kwargs,
    ):
        """

        Parameters
        ----------
        consumer
            The actor we are commanding.
        task_name
            The task to execute in the remote actor
        payload
            A serialisable dictionary with the payload to pass to the task.
        kwargs
            Additional arguments used to update the payload dictionary.

        """

        assert self.replies_queue

        payload = deepcopy(payload)
        payload.update(kwargs)

        headers: HeadersType = {
            "commander_id": f"{self.name}.{consumer}",
            "task": True,
        }

        message_body = {"task": task_name}
        message_body.update(payload)

        correlation_id = str(uuid.uuid4())

        await self._publish_message(
            consumer,
            headers=headers,
            body=message_body,
            correlation_id=correlation_id,
        )

    def add_reply_callback(self, callback_func: ReplyCallbackType):
        """Adds a callback that is called when a new reply is received."""

        if callback_func not in self._callbacks:
            self._callbacks.append(callback_func)

    def remove_reply_callback(self, callback_func: ReplyCallbackType):
        """Removes a reply callback."""

        if callback_func not in self._callbacks:
            raise ValueError("Callback not registered.")

        self._callbacks.remove(callback_func)
