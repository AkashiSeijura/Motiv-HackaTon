import json
import os
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import httpx

from contracts.chat import ChatRequest, Intent
from contracts.events import sse
from eval.test_rules import internet_profile
from eval.test_stand_profiles import PROFILES
from services.agent import main, rules
from services.agent.router import is_apn_follow_up, is_charge_follow_up, kb_query, route_intent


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
            ["reply", "reply", "reply", "handoff"],
        )

    async def test_handoff_carries_only_verified_facts(self):
        profile = internet_profile()
        profile["owner"] = {"msisdn": "9000000001", "fullName": "Имя для теста"}
        profile["billing"]["tariff"] = {"tariffPlan": {"name": "Учебный"}}
        body = ChatRequest(message="Хочу перенести номер. " + "А" * 1977)
        event, = await route_intent(Intent.OTHER_SUPPORT, body, profile, owner_checked=True)
        self.assertEqual(event["type"], "handoff")
        self.assertEqual(event["question"], body.message)
        self.assertIn("100,50 ₽", event["summary"])
        self.assertIn("Учебный", event["summary"])
        self.assertNotIn("9000000001", event["summary"])
        self.assertNotIn("Имя для теста", event["summary"])
        self.assertEqual(event["checked"], ["профиль абонента", "владелец номера"])

        missing_internet = ChatRequest(message="Не работает интернет. " + "А" * 1977)
        fallback, = await route_intent(Intent.INTERNET_DOWN, missing_internet, {})
        self.assertEqual(fallback["buttons"][0]["question"], missing_internet.message)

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
            diagnose.assert_called_once_with(profile, captcha_url=None)
        with patch.object(rules, "explain_charges") as explain:
            explain.return_value = [{"type": "message", "text": "Списания"}]
            self.assertEqual(await route_intent(Intent.CHARGE_DISPUTE, body, profile), explain.return_value)
            explain.assert_called_once_with(profile, body.message)
        with patch.object(rules, "payment_status") as payments:
            payments.return_value = [{"type": "message", "text": "Платежи"}]
            self.assertEqual(await route_intent(Intent.PAYMENT_MISSING, body, profile), payments.return_value)
            payments.assert_called_once_with(profile)
        with patch.object(rules, "negative_balance_topup", return_value=None) as topup:
            await route_intent(Intent.NO_SIGNAL, body, profile)
            topup.assert_called_once_with(profile)

    async def test_cooldown_button_from_config_in_chat_sse(self):
        url = "https://example.test/pay/verify?step=sim"
        profile = PROFILES["9000000002"]

        def nlu_response(request):
            return httpx.Response(200, json={"intent": Intent.INTERNET_DOWN.value})

        cases = (
            (url, profile, "link"),
            ("", profile, "handoff"),
            ("http://example.test/verify", profile, "handoff"),
            ("https:///verify", profile, "handoff"),
            ("https://user@example.test/verify", profile, "handoff"),
            (url, {**profile, "regional_restriction": True}, "regional"),
        )
        for configured, current_profile, expected in cases:
            with self.subTest(configured=configured, expected=expected):
                async with (
                    httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(
                        lambda request: httpx.Response(200, json=current_profile),
                    )) as stand,
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu_response)) as nlu,
                    httpx.AsyncClient(base_url="http://agent", transport=httpx.ASGITransport(main.app)) as agent,
                ):
                    with (
                        patch.dict(os.environ, {"STAND_CAPTCHA_URL": configured}),
                        patch.object(main.app.state, "stand", stand, create=True),
                        patch.object(main.app.state, "nlu", nlu, create=True),
                    ):
                        response = await agent.post("/chat", json={"message": "Не работает интернет"},
                                                    headers={"Authorization": "Bearer learner"})

                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
                event = [json.loads(line[6:]) for line in response.text.splitlines()
                         if line.startswith("data: ")][-1]
                self.assertEqual(event["type"], "message")
                if expected == "regional":
                    self.assertIn("В вашем регионе", event["text"])
                    self.assertEqual([button["label"] for button in event["buttons"]],
                                     ["Доступные сервисы", "Позвать оператора"])
                elif expected == "link":
                    self.assertEqual(event["buttons"], [{"kind": "link", "label": "Пройти проверку", "url": url}])
                else:
                    self.assertIn("исходящий звонок", event["text"])
                    self.assertEqual([button["kind"] for button in event["buttons"]], ["handoff"])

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
        button, = json.loads(sse(response)[6:])["buttons"]
        self.assertEqual((button["kind"], button["question"], button["intent"]),
                         ("handoff", body.message, "internet_down"))
        self.assertIn("настройки APN в базе знаний", button["checked"])
        self.assertIn("inet.ycc.ru", button["summary"])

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


    async def test_apn_follow_up_rechecks_an_outdated_diagnosis(self):
        body = ChatRequest(message="Не помогло", history=[{
            "role": "assistant",
            "content": "Проверьте точку доступа (APN). Если это не поможет, позовите оператора.",
        }])
        profile = internet_profile()
        profile["billing"]["balance"][0]["sum"] = "-20"
        result, = await route_intent(Intent.INTERNET_DOWN, body, profile)
        self.assertEqual(result["type"], "message")
        self.assertEqual(result["buttons"][0]["kind"], "topup")
        self.assertEqual(result["buttons"][0]["amount"], Decimal("30.00"))

        missing, = await route_intent(Intent.INTERNET_DOWN, body, None)
        self.assertEqual(missing["type"], "message")
        self.assertIn("данным профиля", missing["text"])
        self.assertEqual(missing["buttons"][0]["checked"], [])


class PaymentAndSignalRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_payment_missing_shows_payment_history_from_rules(self):
        body = ChatRequest(message="Платёж не зачислился")
        profile = {"billing": {"payment": [{"sum": "300.00", "date": "2026-12-04", "status": "paid"}]}}
        card, = await route_intent(Intent.PAYMENT_MISSING, body, profile)
        self.assertEqual(card["type"], "card")
        self.assertEqual(card["rows"], [{"label": "04.12.2026", "value": "300,00 ₽ · оплачен"}])
        button, = card["buttons"]
        self.assertEqual((button["kind"], button["question"], button["intent"]),
                         ("handoff", body.message, "payment_missing"))

        message, handoff = await route_intent(Intent.PAYMENT_MISSING, body, {"billing": {"payment": []}})
        self.assertEqual((message["type"], handoff["type"]), ("message", "handoff"))
        self.assertEqual((handoff["question"], handoff["intent"]), (body.message, "payment_missing"))
        self.assertEqual(handoff["checked"], ["история платежей", "профиль абонента"])

    async def test_no_signal_with_debt_offers_topup_reference_and_operator(self):
        body = ChatRequest(message="Нет связи")
        queries = []

        async def search_kb(query):
            queries.append(query)
            return ({"title": "Нет сети", "text": "Перезагрузите телефон.", "score": 2.0},)

        event, = await route_intent(Intent.NO_SIGNAL, body, PROFILES["9000000005"], search_kb=search_kb)
        self.assertEqual(queries, [kb_query(Intent.NO_SIGNAL, body)])
        self.assertEqual(event["type"], "message")
        self.assertIn("минимум на 27,35 ₽", event["text"])
        self.assertIn("Перезагрузите телефон.", event["text"])
        topup, operator = event["buttons"]
        self.assertEqual((topup["kind"], topup["label"], topup["amount"]),
                         ("topup", "Пополнить на 27,35 ₽", Decimal("27.35")))
        self.assertEqual((operator["kind"], operator["question"], operator["intent"]),
                         ("handoff", body.message, "no_signal"))
        self.assertIn("27,35 ₽", operator["summary"])
        self.assertEqual(operator["checked"], ["баланс", "база знаний", "профиль абонента"])
        self.assertEqual(json.loads(sse(event)[6:])["buttons"][0]["amount"], 27.35)

    async def test_no_signal_without_debt_shows_reference_then_hands_off(self):
        body = ChatRequest(message="Нет связи")

        async def search_kb(query):
            return ({"title": "Нет сети", "text": "Перезагрузите телефон.", "score": 1.0},)

        async def nothing_found(query):
            return ()

        message, handoff = await route_intent(Intent.NO_SIGNAL, body, internet_profile(), search_kb=search_kb)
        self.assertIn("Перезагрузите телефон.", message["text"])
        self.assertIn("оператор", message["text"])
        self.assertNotIn("buttons", message)
        self.assertEqual((handoff["type"], handoff["question"], handoff["intent"]), ("handoff", body.message, "no_signal"))
        self.assertEqual(handoff["checked"], ["база знаний", "профиль абонента"])

        only, = await route_intent(Intent.NO_SIGNAL, body, internet_profile(), search_kb=nothing_found)
        self.assertEqual((only["type"], only["checked"]), ("handoff", ["профиль абонента"]))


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
        body = ChatRequest(message="Прошу возместить списание сегодня на 22,30 ₽")
        result, = await route_intent(Intent.CHARGE_DISPUTE, body, self.profile, today=self.today)
        self.assertEqual(result["type"], "handoff")
        self.assertEqual(result["question"], body.message)
        self.assertEqual(result["intent"], "charge_dispute")
        self.assertIn("операции в детализации", result["checked"])
        self.assertIn("SMS — 22,30 ₽", result["summary"])
        self.assertNotIn("99,00", result["summary"])

    async def test_refund_after_charge_card_rechecks_the_previous_selection(self):
        body = ChatRequest(message="Верните деньги", history=[
            {"role": "user", "content": "Почему списали 1 декабря 99 ₽?"},
            {"role": "assistant", "content": "Списания из детализации за 01.12.2026\nПодставленная строка: 500,00 ₽"},
        ])
        event, = await route_intent(Intent.CHARGE_DISPUTE, body, self.profile, today=self.today)
        self.assertEqual((event["type"], event["question"]), ("handoff", body.message))
        self.assertIn("Старая подписка — 99,00 ₽", event["summary"])
        self.assertNotIn("22,30", event["summary"])
        self.assertNotIn("500,00", event["summary"])

    async def test_double_charge_refund_hands_off_even_without_matching_operations(self):
        cases = (
            ("Списали дважды, верните деньги", {"operations": []}),
            ("Списали дважды, верните деньги", None),
            ("Верните 17 ₽ за списание", {"operations": [{"price": "99.00"}]}),
        )
        for message, detail in cases:
            with self.subTest(message=message, detail=detail):
                body = ChatRequest(message=message)
                event, = await route_intent(Intent.CHARGE_DISPUTE, body, {"detalization": detail})
                self.assertEqual((event["type"], event["intent"], event["question"]),
                                 ("handoff", "charge_dispute", message))
                self.assertEqual("операции в детализации" in event["checked"], detail is not None)
                self.assertNotIn("99,00", event["summary"])
                self.assertNotIn("buttons", event)
