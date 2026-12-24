
Testing with CLU
================

CLU provides several tools to test actors. A typical example is as follows ::

    import click
    import pytest
    from clu import LegacyActor
    from clu.parsers.click import command_parser
    from clu.testing import setup_test_actor

    @command_parser.command()
    @click.argument('NAME', type=str)
    async def greeter(command, name):
        command.finish(text=f'Hi {name}!')

    @pytest.mark.asyncio
    async def test_actor():

        test_actor = await setup_test_actor(LegacyActor('my_actor',
                                                        host='localhost',
                                                        port=9999))

        # The following is not needed, start() is replaced with an AsyncMock()
        await test_actor.start()

        # Invoke command and wait until it finishes
        command = test_actor.invoke_mock_command('greeter John')
        await command

        # Make sure the command finished successfully
        assert command.status.did_succeed

        # Get the last reply and check its "text" keyword
        last_reply = test_actor.mock_replies[-1]
        assert last_reply.flag == ':'
        assert last_reply['text'] == '"Hi John!"'

What `.setup_test_actor` does is to replace the ``start()`` method of the actor with a mock so that it's not necessary to establish a real connection. It also adds an ``invoke_mock_command`` method that can be used to send test commands to the actor. Instead of replying via the normal actor channel, replies are stored in ``mock_replies`` as `.MockReply` objects.

If using `pytest <https://docs.pytest.org>`__, a normal design pattern is to define the test actor as a fixture ::

    @pytest.fixture
    async def actor():

        _actor = await setup_test_actor(LegacyActor('my_actor', host='localhost', port=9999))

        yield _actor

        # Clear replies
        _actor.mock_replies.clear()

This requires installing `pytest-asyncio <https://github.com/pytest-dev/pytest-asyncio>`__ and setting ``asyncio_mode = "auto"`` in its configuration to be able to define coroutines as fixtures.

`.setup_test_actor` can be used with `.AMQPActor`, `.JSONActor`, and `.LegacyActor`. With an `.AMQPActor`, ``invoke_mock_command`` is a coroutine that returns the command, so it needs to be awaited first ::

    command = await amqp_actor.invoke_mock_command('greeter John')
    await command

API
---

.. automodule:: clu.testing
    :members: setup_test_actor, MockReplyList, MockReply
    :noindex:
