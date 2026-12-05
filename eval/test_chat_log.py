import json
import unittest
from unittest.mock import patch

import httpx

from eval.chat_latency import first_status_times
from services.agent.main import app


class ChatLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_nlu_outage_logs_one_request_and_offers_three_topics(self):
        nlu_ids = []

        def unavailable(request):
            nlu_ids.append(request.headers["X-Request-ID"])
            return httpx.Response(503)

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={}))) as stand,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(
                unavailable)) as nlu,
            httpx.AsyncClient(base_url="http://agent", transport=httpx.ASGITransport(app=app)) as client,
        ):
            with (
                patch.object(app.state, "stand", stand, create=True),
                patch.object(app.state, "nlu", nlu, create=True),
                self.assertLogs("uvicorn.error", level="INFO") as logs,
            ):
                response = await client.post("/chat", json={"message": "Помогите"},
                                             headers={"Authorization": "Bearer private-token"})
        self.assertEqual(response.status_code, 200)
        events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
        self.assertEqual([event["type"] for event in events], ["status", "message"])
        self.assertEqual([b["kind"] for b in events[-1]["buttons"]], ["reply"] * 3 + ["handoff"])
        messages = [record.getMessage() for record in logs.records if record.getMessage().startswith("chat ")]
        self.assertEqual(len(messages), 1)
        self.assertEqual(len(first_status_times(messages)), 1)
        fields = dict(item.split("=", 1) for item in messages[0].split()[1:])
        required = {"first_status_ms", "answer_ms", "profile_ms", "nlu_ms", "intent", "route", "request_id"}
        self.assertTrue(required.issubset(fields), required - fields.keys())
        self.assertEqual(nlu_ids, [fields["request_id"]])
        self.assertGreaterEqual(float(fields["answer_ms"]), float(fields["first_status_ms"]))
        self.assertEqual((fields["intent"], fields["route"]), ("unclear", "message"))
        self.assertRegex(fields["request_id"], r"^[0-9a-f]{32}$")
