import asyncio

from another import Another


def test_lifespan_startup_and_shutdown_do_not_crash():
    app = Another()

    events = iter([
        {"type": "lifespan.startup"},
        {"type": "lifespan.shutdown"},
    ])

    async def receive():
        return next(events)

    messages = []

    async def send(message):
        messages.append(message)

    scope = {"type": "lifespan"}

    asyncio.run(app(scope, receive, send))

    assert messages == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
