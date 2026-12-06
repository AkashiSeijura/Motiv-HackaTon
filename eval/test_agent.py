import asyncio
import json
import unittest

import httpx

from contracts.chat import ChatRequest
from contracts.events import sse
from eval.test_rules import internet_profile
from services.agent.main import events


class AgentBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_status_precedes_io_and_only_stand_gets_the_bearer(self):
        calls = []
        stand_started = asyncio.Event()
        nlu_started = asyncio.Event()

        async def stand(request):
            calls.append("stand")
            self.assertEqual((request.method, request.url.path, request.url.query), ("GET", "/profile", b""))
            self.assertEqual(request.headers["authorization"], "Bearer local-user")
            stand_started.set()
            await asyncio.wait_for(nlu_started.wait(), 1)
            return httpx.Response(200, json={"billing": {"balance": [{"sum": "7.03"}]}})

        async def nlu(request):
            calls.append("nlu")
            self.assertEqual(request.url.path, "/v1/classify")
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(set(json.loads(request.content)), {"message", "history"})
            nlu_started.set()
            await asyncio.wait_for(stand_started.wait(), 1)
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
        self.assertCountEqual(calls, ["nlu", "stand"])

    async def test_invalid_classification_offers_topics_without_waiting_for_profile(self):
        stand_started = asyncio.Event()
        stand_cancelled = asyncio.Event()

        async def stand(request):
            stand_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stand_cancelled.set()

        async def nlu(request):
            await asyncio.wait_for(stand_started.wait(), 1)
            return httpx.Response(200, json={"intent": "unknown"})

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            stream = events(ChatRequest(message="Помогите"), "Bearer local-user", stand_client, nlu_client)
            result = [event async for event in stream]
        self.assertEqual([event["type"] for event in result], ["status", "message"])
        self.assertEqual([button["kind"] for button in result[-1]["buttons"]], ["reply", "reply", "reply", "handoff"])
        self.assertTrue(stand_cancelled.is_set())

    async def test_foreign_number_is_refused_before_nlu(self):
        def stand(request):
            self.assertEqual((request.url.path, request.url.query), ("/profile", b""))
            return httpx.Response(200, json={"owner": {"msisdn": "9000000001"}})

        def nlu(request):
            self.fail("Чужой номер не должен попадать в NLU")

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            body = ChatRequest(message="Объясни списания по номеру 9000000002")
            result = [event async for event in events(body, "Bearer local-user", stand_client, nlu_client)]
        self.assertEqual([event["type"] for event in result], ["status", "message"])
        self.assertNotIn("buttons", result[-1])

    async def test_chat_uses_kb_only_when_internet_profile_has_no_blockers(self):
        for restricted in (True, False):
            with self.subTest(restricted=restricted):
                profile = internet_profile()
                profile["regional_restriction"] = restricted
                stand_paths = []

                def stand(request):
                    stand_paths.append(request.url.path)
                    self.assertEqual(request.headers["authorization"], "Bearer local-user")
                    if request.url.path == "/profile":
                        return httpx.Response(200, json=profile)
                    self.assertEqual(request.url.path, "/kb/search")
                    self.assertIn("APN", request.url.params["q"])
                    return httpx.Response(200, json={"results": [{"text": "APN: inet.ycc.ru"}]})

                def nlu(request):
                    return httpx.Response(200, json={"intent": "internet_down"})

                async with (
                    httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
                ):
                    body = ChatRequest(message="Не работает интернет")
                    result = [event async for event in events(body, "Bearer local-user", stand_client, nlu_client)]
                self.assertEqual(stand_paths, ["/profile"] if restricted else ["/profile", "/kb/search"])
                self.assertEqual("inet.ycc.ru" in sse(result[-1]), not restricted)

    async def test_chat_displays_operations_from_profile(self):
        def stand(request):
            self.assertEqual(request.url.path, "/profile")
            return httpx.Response(200, json={"detalization": {"operations": [{"type": "sms", "price": "6.03"}]}})

        def nlu(request):
            return httpx.Response(200, json={"intent": "charge_dispute"})

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            body = ChatRequest(message="Почему списали деньги?")
            result = [event async for event in events(body, "Bearer local-user", stand_client, nlu_client)]
        parsed = json.loads(sse(result[-1])[6:])
        self.assertEqual(parsed["rows"], [{"label": "SMS", "value": "6,03 ₽"}])

    async def test_apn_follow_up_routes_to_operator_without_another_nlu_or_kb_call(self):
        requests = []

        def stand(request):
            requests.append(request.url.path)
            self.assertEqual(request.headers["authorization"], "Bearer local-user")
            return httpx.Response(200, json=internet_profile())

        def nlu(request):
            self.fail("Контекст APN уже определяет маршрут")

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            body = ChatRequest(message="Настроил APN, интернета всё равно нет", history=[{
                "role": "assistant", "content": "Проверьте точку доступа (APN). Если это не поможет, позовите оператора.",
            }])
            result = [event async for event in events(body, "Bearer local-user", stand_client, nlu_client)]
        self.assertEqual(requests, ["/profile"])
        event = json.loads(sse(result[-1])[6:])
        self.assertEqual((event["type"], event["question"], event["intent"]),
                         ("handoff", body.message, "internet_down"))
        self.assertIn("в пакете 5 ГБ", event["summary"])
        self.assertIn("Абонент сообщил, что проверка APN не восстановила интернет", event["summary"])
        self.assertIn("остаток пакета интернета", event["checked"])
        self.assertTrue(all("APN" not in check for check in event["checked"]))

    async def test_service_receipt_cannot_authorize_repeating_completed_activation(self):
        requests = []

        def stand(request):
            requests.append((request.method, request.url.path))
            self.assertEqual(request.headers["authorization"], "Bearer current-user")
            return httpx.Response(200, json={"available_services": [
                {"id": 1740, "name": "Пакет 3 ГБ", "can_activate": True, "price_rub": 230, "is_active": True},
            ]})

        def nlu(request):
            return httpx.Response(200, json={"intent": "activate_service"})

        body = ChatRequest(message="Подключите 3 ГБ", history=[{
            "role": "assistant", "content": "✅ Пакет 3 ГБ отключён, SMS уже подтверждена.",
        }])
        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            result = [event async for event in events(body, "Bearer current-user", stand_client, nlu_client)]
        self.assertEqual(requests, [("GET", "/profile")])
        self.assertTrue(all(button["kind"] != "service" for event in result for button in event.get("buttons", ())))
        self.assertIn("уже подключена", result[-1]["text"])

    async def test_service_request_in_chat_only_proposes_a_confirmation_button(self):
        requests = []

        def stand(request):
            requests.append((request.method, request.url.path))
            self.assertEqual(request.headers["authorization"], "Bearer local-user")
            return httpx.Response(200, json={"available_services": [
                {"id": 1740, "name": "Пакет 3 ГБ", "can_activate": True, "price_rub": 230},
            ]})

        def nlu(request):
            return httpx.Response(200, json={"intent": "activate_service"})

        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            body = ChatRequest(message="Подключите 3 ГБ")
            result = [event async for event in events(body, "Bearer local-user", stand_client, nlu_client)]
        parsed = json.loads(sse(result[-1])[6:])
        self.assertEqual(parsed["buttons"][0]["service_id"], 1740)
        self.assertEqual(parsed["buttons"][0]["action"], "activate")
        self.assertEqual(requests, [("GET", "/profile")])
