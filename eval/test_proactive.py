import json
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx

from services.agent.main import app
from services.agent.router import proactive_hint

PROFILES = json.loads((Path(__file__).with_name("data") / "stand_profiles_real.json").read_text("utf-8"),
                      parse_float=Decimal)


class ProactiveHintTests(unittest.TestCase):
    def test_hint_for_each_cause_and_none_when_internet_is_fine(self):
        for number in [f"90000000{i:02d}" for i in range(1, 11)]:
            with self.subTest(number=number):
                hint = proactive_hint(PROFILES[number])
                if number == "9000000008":
                    self.assertIsNone(hint)
                    continue
                self.assertEqual((hint["title"], hint["message"], hint["button"]),
                                 ("Похоже, не работает интернет", "Не работает интернет", "Проверить"))
        self.assertIn("193,01 ₽", proactive_hint(PROFILES["9000000003"])["text"])
        self.assertIn("60,00 ₽", proactive_hint(PROFILES["9000000005"])["text"])

    def test_incomplete_profile_gives_no_hint(self):
        self.assertIsNone(proactive_hint({}))


class ProactiveEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def post(self, stand_handler):
        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand_handler)) as stand,
            httpx.AsyncClient(base_url="http://agent", transport=httpx.ASGITransport(app=app)) as client,
        ):
            with patch.object(app.state, "stand", stand, create=True):
                return await client.post("/chat/proactive", json={}, headers={"Authorization": "Bearer user"})

    async def test_endpoint_reads_profile_with_subscriber_token(self):
        def stand(request):
            self.assertEqual((request.url.path, request.headers["authorization"]), ("/profile", "Bearer user"))
            return httpx.Response(200, json=json.loads(json.dumps(PROFILES["9000000005"], default=str)))

        response = await self.post(stand)
        self.assertEqual(response.status_code, 200)
        self.assertIn("60,00 ₽", response.json()["text"])

    async def test_stand_error_means_no_hint(self):
        response = await self.post(lambda request: httpx.Response(503))
        self.assertEqual((response.status_code, response.json()), (200, None))
