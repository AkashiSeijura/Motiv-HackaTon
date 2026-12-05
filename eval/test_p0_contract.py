import asyncio
import json
import os
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from contracts.chat import ChatRequest, Classification
from services.nlu.main import app


class ClassificationTests(unittest.TestCase):
    def test_compatibility_and_boundaries(self):
        self.assertEqual(Classification.model_validate({"intent": "balance"}).intent, "balance")
        value = Classification.model_validate({"intent": "balance", "confidence": 0.5,
            "secondary_intent": "roaming", "entities": {"amount": "10.25", "date": "2026-12-05", "service": "Гороскоп"}})
        self.assertEqual(value.entities.amount, Decimal("10.25"))
        self.assertEqual(value.entities.date, date(2026, 12, 5))
        for body in ({"intent": "balance", "confidence": 1.01},
                     {"intent": "balance", "confidence": -0.01},
                     {"intent": "balance", "secondary_intent": "balance"},
                     {"intent": "balance", "secondary_intent": "off_topic"},
                     {"intent": "balance", "extra": 1},
                     {"intent": "balance", "entities": {"other": 1}}):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                Classification.model_validate(body)


class ChatRequestTests(unittest.TestCase):
    def test_unicode_message_and_history_limits(self):
        turn = {"role": "assistant", "content": "🛰" * 1200}
        request = ChatRequest(message="🛰" * 2000, history=[turn] * 12)
        self.assertEqual(request.message, "🛰" * 2000)
        self.assertEqual(request.history[-1].content, "🛰" * 1200)
        for body in ({"message": "🛰" * 2001}, {"message": "😃", "history": [turn] * 13},
                     {"message": "😃", "history": [{**turn, "content": "🛰" * 1201}]}):
            with self.subTest(fields=list(body)), self.assertRaises(ValidationError):
                ChatRequest.model_validate(body)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_classification_and_answer(self):
        def provider(request):
            payload = json.loads(request.content)
            if payload.get("max_tokens") == 250:
                answer_data = json.loads(payload["messages"][1]["content"])
                self.assertEqual(answer_data["question"], "Баланс?")
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                    "message": {"content": '{"text":"На счёте 10 ₽."}'}}]})
            return httpx.Response(200, json={"choices": [{"message": {"content":
                '{"intent":"balance","secondary_intent":"roaming","confidence":0.9}'}}]})

        with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test"}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://model/v1", transport=httpx.MockTransport(provider)) as model, \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                with patch.object(app.state, "client", model):
                    classified = await nlu.post("/v1/classify", json={"message": "Баланс и роуминг"})
                    answer = await nlu.post("/v1/answer", json={
                        "question": "Баланс? Authorization: Bearer synthetic-secret", "intent": "balance",
                        "draft": "На счёте 10 ₽.", "facts": {"balance": "10 ₽"}})
        self.assertEqual(classified.json()["secondary_intent"], "roaming")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.json(), {"text": "На счёте 10 ₽."})

    async def test_answer_unavailable_and_truncated(self):
        with patch.dict(os.environ, {"LLM_BASE_URL": "", "LLM_MODEL": ""}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                answer = await nlu.post("/v1/answer", json={"question": "Баланс?", "intent": "balance",
                    "draft": "На счёте 10 ₽.", "facts": {"balance": "10 ₽"}})
        self.assertEqual(answer.status_code, 503)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_secondary_button_and_untrusted_entities(self):
        from contracts.chat import ChatRequest
        from services.agent.main import events

        profile = {"billing": {"balance": "13"}}
        async def route(intent, body, actual_profile, **kwargs):
            self.assertEqual(intent, "balance")
            self.assertEqual(actual_profile, profile)
            return [{"type": "message", "text": "Баланс проверен."}]

        classification = {"intent": "balance", "secondary_intent": "roaming",
                          "entities": {"amount": "99999", "service": "Придуманная"}}
        async with httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=profile))) as stand, \
                httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=classification))) as nlu:
            with patch("services.agent.main.route_intent", route):
                result = [item async for item in events(ChatRequest(message="Баланс и роуминг"), "Bearer test", stand, nlu)]
        self.assertEqual(result[0]["type"], "status")
        self.assertEqual(result[-1]["buttons"][0]["kind"], "reply")
        self.assertNotIn("99999", str(result))
        self.assertNotIn("Придуманная", str(result))


class AnswerSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_invalid_model_output(self):
        cases = [
            ('{"text":"На счёте 10 ₽.","extra":1}', "stop"),
            ('{"text":"На счёте 10 ₽', "stop"),
            ('{"text":"На счёте 10 ₽."}', "length"),
            ('{"text":"На счёте 10.00 ₽."}', "stop"),
            ('{"text":"На счёте 10 ₽…"}', "stop"),
            ('{"text":"На счёте 10 ₽. Раз. Два. Три."}', "stop"),
            ('{"text":"На счёте 10 ₽. Перейдите на example.com."}', "stop"),
            ('{"text":"Я верну 10 ₽."}', "stop"),
        ]
        for content, finish in cases:
            with self.subTest(content=content):
                def provider(request):
                    return httpx.Response(200, json={"choices": [{"finish_reason": finish,
                        "message": {"content": content}}]})
                with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test"}):
                    async with app.router.lifespan_context(app), \
                            httpx.AsyncClient(base_url="http://model/v1", transport=httpx.MockTransport(provider)) as model, \
                            httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                        with patch.object(app.state, "client", model):
                            answer = await nlu.post("/v1/answer", json={"question": "Баланс?", "intent": "balance",
                                "draft": "На счёте 10 ₽.", "facts": {"balance": "10 ₽"}})
                self.assertEqual(answer.status_code, 503)

    async def test_classification_model_http_error_uses_rules(self):
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test"}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://model/v1", transport=httpx.MockTransport(
                        lambda request: httpx.Response(503))) as model, \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                with patch.object(app.state, "client", model):
                    answer = await nlu.post("/v1/classify", json={"message": "Не работает интернет"})
        self.assertEqual(answer.json(), {"intent": "internet_down"})


class EntityBillingTests(unittest.IsolatedAsyncioTestCase):
    async def test_entities_are_checked_against_current_operations(self):
        from contracts.chat import ChatRequest, Entities, Intent
        from services.agent.router import route_intent
        profile = {"detalization": {"operations": [
            {"date": "2026-12-05", "price": 10, "description": "Гороскоп", "service_id": 1},
            {"date": "2026-12-04", "price": 20, "description": "Музыка", "service_id": 2},
        ]}}
        body = ChatRequest(message="Почему 05.12.2026 списали 10 рублей за «Гороскоп»?")
        found = await route_intent(Intent.CHARGE_DISPUTE, body, profile,
            entities=Entities(amount=10, date="2026-12-05", service="Гороскоп"))
        missing = await route_intent(Intent.CHARGE_DISPUTE, body, profile,
            entities=Entities(amount=999, date="2026-12-05", service="Гороскоп"))
        self.assertIn("Гороскоп", str(found))
        self.assertNotIn("Музыка", str(found))
        self.assertEqual(found, missing)
        self.assertNotIn("999", str(missing))

    async def test_secondary_button_text_uses_local_classification(self):
        from services.agent.main import _SECONDARY_TOPICS
        from services.nlu.main import local_intent
        for intent, text in _SECONDARY_TOPICS.items():
            with self.subTest(intent=intent):
                self.assertEqual(local_intent(text), intent)


class AdditionalSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_negative_fact_cannot_be_rewritten_as_positive(self):
        def provider(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": '{"text":"Баланс 17,35 ₽."}'}}]})
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test"}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://model/v1", transport=httpx.MockTransport(provider)) as model, \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                with patch.object(app.state, "client", model):
                    result = await nlu.post("/v1/answer", json={"question": "Баланс?", "intent": "balance",
                        "draft": "Баланс -17,35 ₽.", "facts": {"balance": "-17,35 ₽"}})
        self.assertEqual(result.status_code, 503)

    async def test_url_without_model_is_available_but_answer_returns_503(self):
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": ""}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                result = await nlu.post("/v1/answer", json={"question": "Баланс?", "intent": "balance",
                    "draft": "Баланс 10 ₽.", "facts": {"balance": "10 ₽"}})
        self.assertEqual(result.status_code, 503)

    async def test_classification_truncation_is_unclear(self):
        def provider(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "length",
                "message": {"content": '{"intent":"balance"}'}}]})
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test"}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://model/v1", transport=httpx.MockTransport(provider)) as model, \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                with patch.object(app.state, "client", model):
                    result = await nlu.post("/v1/classify", json={"message": "Баланс"})
        self.assertEqual(result.json(), {"intent": "unclear"})


class ModelProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_primary_survives_invalid_optional_and_markdown(self):
        replies = iter([
            '```json\n{"intent":"balance","secondary_intent":"balance","confidence":1.2}\n```',
            '{"intent":"roaming","entities":{"amount":"oops"},"unexpected":1}',
            '{"intent":"not_a_label","confidence":0.5}',
            '{"intent":"balance"',
        ])
        def provider(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": next(replies)}}]})
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test"}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://model/v1", transport=httpx.MockTransport(provider)) as model, \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                with patch.object(app.state, "client", model):
                    results = [(await nlu.post("/v1/classify", json={"message": "Тест"})).json()
                               for _ in range(4)]
        self.assertEqual(results, [{"intent": "balance"}, {"intent": "roaming"},
                                   {"intent": "unclear"}, {"intent": "unclear"}])


class SecondaryLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_click_does_not_offer_another_secondary(self):
        from contracts.chat import ChatRequest
        from services.agent.main import events
        async def route(intent, body, profile, **kwargs):
            self.assertEqual(intent, "quota")
            return [{"type": "card", "title": "Остатки", "rows": []}]
        classification = {"intent": "quota", "secondary_intent": "balance"}
        async with httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={}))) as stand, \
                httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=classification))) as nlu:
            with patch("services.agent.main.route_intent", route):
                result = [item async for item in events(ChatRequest(message="Остаток пакета"),
                                                       "Bearer test", stand, nlu)]
        self.assertEqual([item["type"] for item in result], ["status", "status", "card"])

    async def test_fenced_answer_still_validates(self):
        def provider(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": '```json\n{"text":"На счёте 10 ₽."}\n```'}}]})
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://model/v1", "LLM_MODEL": "test"}):
            async with app.router.lifespan_context(app), \
                    httpx.AsyncClient(base_url="http://model/v1", transport=httpx.MockTransport(provider)) as model, \
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.ASGITransport(app)) as nlu:
                with patch.object(app.state, "client", model):
                    result = await nlu.post("/v1/answer", json={"question": "Баланс?", "intent": "balance",
                        "draft": "На счёте 10 ₽.", "facts": {"balance": "10 ₽"}})
        self.assertEqual(result.json(), {"text": "На счёте 10 ₽."})


class ModelHintTests(unittest.IsolatedAsyncioTestCase):
    async def test_implicit_date_filters_billing_without_actions(self):
        from contracts.chat import ChatRequest, Entities, Intent
        from services.agent.router import route_intent
        profile = {"detalization": {"operations": [
            {"date": "2026-12-04", "price": 10, "name": "Радио", "service_id": 1},
            {"date": "2026-12-03", "price": 20, "name": "Музыка", "service_id": 2},
        ]}, "available_services": [{"id": 1, "name": "Радио", "is_active": True, "can_deactivate": True}]}
        result, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message="Что списали в прошлую пятницу?"),
            profile, entities=Entities(date="2026-12-04"))
        self.assertEqual(result["rows"], [{"label": "Радио", "value": "10,00 ₽"}])
        self.assertNotIn("service", [button["kind"] for button in result.get("buttons", [])])
        missing, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message="Что списали в прошлую пятницу?"),
            profile, entities=Entities(date="2026-11-27"))
        self.assertIn("не нашёл", missing["text"])
        unknown, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message="Что списали?"),
            profile, entities=Entities(service="Неизвестная"))
        self.assertIn("не нашёл", unknown["text"])
        self.assertNotIn("buttons", unknown)
        all_charges, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message="Покажи все списания"),
            profile, entities=Entities(date="2026-12-04"))
        self.assertEqual(all_charges["rows"][-1], {"label": "Итого", "value": "30,00 ₽"})
