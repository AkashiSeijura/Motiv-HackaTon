import json
import unittest
from datetime import date
from unittest.mock import patch

from contracts.chat import ChatRequest, Intent
from contracts.events import sse
from eval.test_rules import internet_profile
from services.agent import rules
from services.agent.router import is_apn_follow_up, is_charge_follow_up, route_intent


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_contract_intent_has_a_route(self):
        body = ChatRequest(message="Помогите с услугами Мотива")
        for intent in Intent:
            with self.subTest(intent=intent):
                result = await route_intent(intent, body, internet_profile())
                self.assertTrue(result)
                for event in result:
                    self.assertEqual(json.loads(sse(event)[6:])["type"], event["type"])
        self.assertEqual((await route_intent(Intent.OFF_TOPIC, body, None))[0]["type"], "message")
        self.assertEqual(
            [b["kind"] for b in (await route_intent(Intent.UNCLEAR, body, None))[0]["buttons"]],
            ["reply", "reply", "reply"],
        )

    async def test_handoff_carries_only_verified_facts_and_caps_the_question(self):
        profile = internet_profile()
        profile["owner"] = {"msisdn": "9000000001", "fullName": "Имя для теста"}
        profile["billing"]["tariff"] = {"tariffPlan": {"name": "Учебный"}}
        body = ChatRequest(message="Хочу перенести номер. " + "А" * 2100)
        event, = await route_intent(Intent.OTHER_SUPPORT, body, profile, owner_checked=True)
        self.assertEqual(event["type"], "handoff")
        self.assertEqual(event["question"], body.message[:2000])
        self.assertIn("100,50 ₽", event["summary"])
        self.assertIn("Учебный", event["summary"])
        self.assertNotIn("9000000001", event["summary"])
        self.assertNotIn("Имя для теста", event["summary"])
        self.assertEqual(event["checked"], ["профиль абонента", "владелец номера"])

        missing_internet = ChatRequest(message="Не работает интернет. " + "А" * 2100)
        fallback, = await route_intent(Intent.INTERNET_DOWN, missing_internet, {})
        self.assertEqual(fallback["buttons"][0]["question"], missing_internet.message[:2000])

    async def test_rules_use_agreed_signatures(self):
        profile = internet_profile()
        body = ChatRequest(message="Отключите подписку")
        for intent, name in ((Intent.TARIFF, "tariff_card"), (Intent.QUOTA, "quota_card"),
                             (Intent.CHARGE_DATE, "charge_date_card")):
            with self.subTest(intent=intent), patch.object(rules, name) as render:
                render.return_value = {"type": "card", "title": "Проверка", "rows": []}
                self.assertEqual(await route_intent(intent, body, profile), [render.return_value])
                render.assert_called_once_with(profile)
        with patch.object(rules, "service_offer") as offer:
            offer.return_value = [{"type": "message", "text": "Подтвердите выбор услуги"}]
            self.assertEqual(await route_intent(Intent.DEACTIVATE_SERVICE, body, profile), offer.return_value)
            offer.assert_called_once_with(profile, "deactivate", body.message)
        with patch.object(rules, "diagnose_internet") as diagnose:
            diagnose.return_value = [{"type": "message", "text": "Диагностика"}]
            self.assertEqual(await route_intent(Intent.INTERNET_DOWN, body, profile), diagnose.return_value)
            diagnose.assert_called_once_with(profile)
        with patch.object(rules, "explain_charges") as explain:
            explain.return_value = [{"type": "message", "text": "Списания"}]
            self.assertEqual(await route_intent(Intent.CHARGE_DISPUTE, body, profile), explain.return_value)
            explain.assert_called_once_with(profile, body.message)

    async def test_apn_ignores_mms_sections_and_handles_text_follow_up(self):
        body = ChatRequest(message="Интернет не работает")
        profile = internet_profile()

        async def load_apn():
            return (
                {"title": "Настройки MMS", "text": "APN: mms.example.test"},
                {"section": "Мобильный интернет", "text": "APN: inet.ycc.ru"},
            )

        response, = await route_intent(Intent.INTERNET_DOWN, body, profile, load_apn=load_apn)
        self.assertIn("inet.ycc.ru", response["text"])
        self.assertNotIn("mms.example.test", response["text"])

        follow_up = ChatRequest(
            message="Проверил APN, не помогло",
            history=[{"role": "assistant", "content": response["text"]}],
        )

        async def unexpected_kb():
            self.fail("После ответа абонента не нужно повторно читать базу знаний")

        self.assertTrue(is_apn_follow_up(follow_up))
        event, = await route_intent(Intent.INTERNET_DOWN, follow_up, profile, load_apn=unexpected_kb)
        self.assertEqual(event["type"], "handoff")
        self.assertIn("APN", event["summary"])
        self.assertEqual(event["question"], follow_up.message)


class ChargeRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.today = date(2026, 12, 5)
        self.profile = {
            "detalization": {"operations": [
                {"type": "sms", "price": "22.30", "date": "2026-12-05"},
                {"type": "fee", "price": "99.00", "date": "2026-12-01",
                 "service_id": 510, "description": "Старая подписка"},
                {"type": "fee", "price": "22.30", "at": "2026-12-04T15:00:00+05:00",
                 "service_id": 510, "description": "Старая подписка"},
            ]},
            "available_services": [
                {"id": 510, "name": "Старая подписка", "is_active": True, "can_deactivate": True},
            ],
        }

    async def test_only_selected_charge_can_offer_an_action(self):
        request = ChatRequest(message="Почему сегодня списали 22,30 ₽?")
        result, = await route_intent(Intent.CHARGE_DISPUTE, request, self.profile, today=self.today)
        self.assertEqual(result["rows"], [{"label": "SMS", "value": "22,30 ₽"}])
        self.assertEqual([b["kind"] for b in result["buttons"]], ["handoff"])

        request = ChatRequest(message="Почему списали 1 декабря за услугу Старая подписка?")
        result, = await route_intent(Intent.CHARGE_DISPUTE, request, self.profile, today=self.today)
        self.assertEqual(result["rows"][0]["value"], "99,00 ₽")
        self.assertEqual(result["buttons"][0]["service_id"], 510)

    async def test_amount_matching_one_service_needs_no_clarification(self):
        profile = {
            "detalization": {"operations": [
                {"type": "fee", "price": "15", "date": "2026-12-01", "service_id": 2102, "name": "Гороскоп"},
                {"type": "fee", "price": "15", "date": "2026-11-30", "service_id": 2102, "name": "Гороскоп"},
                {"type": "fee", "price": "3", "date": "2026-11-30", "service_id": 2101, "name": "Мелодия"},
            ]},
            "available_services": [{"id": 2102, "name": "Гороскоп", "is_active": True, "can_deactivate": True}],
        }
        request = ChatRequest(message="Почему списали 15 рублей?")
        result, = await route_intent(Intent.CHARGE_DISPUTE, request, profile, today=self.today)
        self.assertEqual(result["rows"], [{"label": "Гороскоп", "value": "2 × 15,00 ₽ = 30,00 ₽"}])
        self.assertEqual(result["buttons"][0]["service_id"], 2102)

    async def test_amount_ambiguity_can_be_resolved_by_follow_up(self):
        request = ChatRequest(message="Почему списали 22,30?")
        clarification, = await route_intent(Intent.CHARGE_DISPUTE, request, self.profile, today=self.today)
        self.assertEqual(clarification["type"], "message")
        self.assertNotIn("buttons", clarification)

        follow_up = ChatRequest(
            message="Вчера",
            history=[{"role": "user", "content": request.message},
                     {"role": "assistant", "content": clarification["text"]}],
        )
        self.assertTrue(is_charge_follow_up(follow_up))
        result, = await route_intent(Intent.CHARGE_DISPUTE, follow_up, self.profile, today=self.today)
        self.assertEqual(result["rows"], [{"label": "Старая подписка", "value": "22,30 ₽"}])
        self.assertEqual(result["buttons"][0]["service_id"], 510)

    async def test_refund_never_returns_a_service_button(self):
        body = ChatRequest(message="Прошу возместить списание 22,30 ₽")
        result, = await route_intent(Intent.CHARGE_DISPUTE, body, self.profile, today=self.today)
        self.assertEqual(result["type"], "handoff")
        self.assertEqual(result["question"], body.message)
