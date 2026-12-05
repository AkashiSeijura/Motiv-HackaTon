import json
import unittest

import httpx

from contracts.chat import ChatRequest
from services.agent.main import events


class AgentBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_status_precedes_io_and_only_stand_gets_the_bearer(self):
        calls = []

        def stand(request):
            calls.append("stand")
            self.assertEqual((request.method, request.url.path, request.url.query), ("GET", "/profile", b""))
            self.assertEqual(request.headers["authorization"], "Bearer local-user")
            return httpx.Response(200, json={"billing": {"balance": [{"sum": "7.03"}]}})

        def nlu(request):
            calls.append("nlu")
            self.assertEqual(request.url.path, "/v1/classify")
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(set(json.loads(request.content)), {"message", "history"})
            return httpx.Response(200, json={"intent": "balance"})

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            stream = events(ChatRequest(message="Баланс"), "Bearer local-user", stand_client, nlu_client)
            self.assertEqual((await anext(stream))["type"], "status")
            self.assertEqual(calls, [])
            rest = [event async for event in stream]
        self.assertEqual(rest[-1]["rows"][0]["value"], "7,03 ₽")
        self.assertEqual(calls, ["nlu", "stand"])

    async def test_invalid_classification_stops_before_billing(self):
        def stand(request):
            self.fail("Для неизвестного намерения не требуется профиль")

        def nlu(request):
            return httpx.Response(200, json={"intent": "unknown"})

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            stream = events(ChatRequest(message="Помогите"), "Bearer local-user", stand_client, nlu_client)
            self.assertEqual([event["type"] async for event in stream], ["status", "error"])
