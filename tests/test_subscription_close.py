"""What a subscription's task returns once the subscription has ended."""

import asyncio
import unittest

from montycat.core.utils import send_data

STARTED = b'{"status":true,"message":"Subscription started","payload":null,"error":null}\n'


class SubscriptionCloseTests(unittest.IsolatedAsyncioTestCase):
    async def _subscribe(self, stop_event, on_event, server_closes):
        async def handle(reader, writer):
            await reader.readline()
            writer.write(STARTED)
            await writer.drain()
            if not server_closes:
                await reader.read()  # until the client leaves
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            return await asyncio.wait_for(
                send_data(
                    "127.0.0.1", port, b'{"subscribe":true}',
                    callback=on_event, stop_event=stop_event,
                ),
                timeout=5,
            )
        finally:
            server.close()
            await server.wait_closed()

    async def test_a_connection_closed_by_the_server_is_named(self):
        # A stop event that is never set must not hide the closure.
        for stop_event in (None, asyncio.Event()):
            with self.subTest(stop_event=stop_event is not None):
                result = await self._subscribe(
                    stop_event, lambda _: None, server_closes=True
                )
                self.assertEqual(
                    result, "Error: subscription connection closed by the server"
                )

    async def test_a_stopped_subscription_returns_none(self):
        stop_event = asyncio.Event()
        result = await self._subscribe(
            stop_event, lambda _: stop_event.set(), server_closes=False
        )
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
