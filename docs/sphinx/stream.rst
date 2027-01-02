.. _stream:

Archiving replies
=================

RabbitMQ delivers each reply to the clients that are connected at that moment and then forgets it. To be able to recover past replies CLU can archive them in a `stream <https://www.rabbitmq.com/docs/streams>`__, a type of queue that keeps the messages on disk after they have been read. The actors and clients do not need to do anything, and continue to work in the same way if the stream is not available.

Streams require RabbitMQ 3.9 or later, and filtering the messages by actor requires 3.13 or later.

Creating the stream
-------------------

The `clu-stream-keeper.py <https://github.com/sdss/clu/blob/main/scripts/clu-stream-keeper.py>`__ script creates the stream and makes sure that it continues recording. It is a single file that only needs Python 3.9 or later, without CLU or any other package, so it can be copied to the computer that runs RabbitMQ. To try it run ::

    python3 clu-stream-keeper.py --once

which creates the stream, and exits with an error code if it is not recording. Without ``--once`` it checks the stream every 30 seconds, and logs an error that includes ``NOT recording`` if it does not work. The password is read from the ``CLU_RABBITMQ_PASSWORD`` environment variable. Use ``--help`` for all the options.

The script is meant to run as a systemd service. The `clu-stream-keeper.service <https://github.com/sdss/clu/blob/main/scripts/clu-stream-keeper.service>`__ file includes the instructions to install it. To see the errors run ::

    journalctl -u clu-stream-keeper -p err

It is the broker that stores the messages, so they are not lost if the service stops.

By default the stream is called ``clu_archive`` and keeps the messages for seven days, or up to 20 GB, whatever happens first. Use ``--max-age`` and ``--max-bytes`` to change it, and make sure that there is enough disk: if RabbitMQ reaches its disk limit it blocks all the actors. The limits are set when the stream is created. To change them the stream must be deleted first, which also deletes the messages. The script never does it, and logs an error if the limits do not match.

The actors wait for the broker to confirm each reply. If the stream stops responding they continue to work, but the unconfirmed replies accumulate in memory. If it cannot be fixed, remove the binding between the exchange and the stream.

.. warning::
    Do not bind a stream, or any other queue, to ``#`` or ``command.#``. RabbitMQ would be able to deliver the commands to an actor that is not connected, and they would never fail.

Reading the stream
------------------

Use ``x-stream-offset`` to select the time at which to start reading. The following example prints the replies of ``my_actor`` during the last hour ::

    import asyncio
    from datetime import datetime, timedelta, timezone

    import aio_pika

    async def main():
        now = datetime.now(timezone.utc)
        start = now - timedelta(hours=1)

        async with await aio_pika.connect("amqp://guest:guest@localhost/") as connection:
            channel = await connection.channel()
            await channel.set_qos(prefetch_count=100)

            stream = await channel.get_queue("clu_archive", ensure=False)
            messages = stream.iterator(
                arguments={
                    "x-stream-offset": start,
                    "x-stream-filter": "my_actor",
                    "x-stream-match-unfiltered": True,
                },
                timeout=2,
            )

            async with messages:
                try:
                    async for message in messages:
                        async with message.process():
                            if message.headers["sender"] != "my_actor":
                                continue
                            if message.timestamp < start:
                                continue
                            if message.timestamp > now:
                                break
                            print(message.timestamp, message.body.decode())
                except asyncio.TimeoutError:
                    pass  # There are no more messages.

    asyncio.run(main())

Some details to consider:

- The filter is approximate, so the ``sender`` and the timestamp of each message must be checked again.
- The filter uses the ``x-stream-filter-value`` header. Replies without it are only included with ``x-stream-match-unfiltered``.
- The stream also has messages sent by the script, with ``stream-keeper`` as sender, which are used to check that it works.
