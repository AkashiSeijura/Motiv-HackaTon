"""Ошибки, найденные прогоном на боевом стенде в ночь на 6 декабря."""

import json
import unittest

from pydantic import ValidationError

from contracts.chat import ChatRequest, Intent
from contracts.events import sse
from services.agent.router import is_operator_request, route_intent
from services.agent.rules import service_offer


def _services():
    return {"available_services": [
        {"id": 1244, "name": "Мобильный интернет", "is_active": True, "can_activate": False, "can_deactivate": True},
        {"id": 1740, "name": "Пакет интернета 3 ГБ", "is_active": False, "can_activate": True, "can_deactivate": False},
        {"id": 113, "name": "Переадресация", "is_active": True, "can_activate": False, "can_deactivate": True},
        {"id": 2101, "name": "Мелодия вместо гудка", "is_active": True, "can_activate": False, "can_deactivate": True},
        {"id": 2102, "name": "Контент-подписка «Гороскоп дня»", "is_active": True,
         "can_activate": False, "can_deactivate": True},
    ]}


class OperatorRequestTests(unittest.IsolatedAsyncioTestCase):
    def test_detects_only_short_explicit_requests(self):
        for text in ("позови оператора", "Позовите живого человека!", "хочу поговорить с человеком",
                     "соедините со специалистом", "нужен оператор"):
            with self.subTest(text=text):
                self.assertTrue(is_operator_request(ChatRequest(message=text)))
        # «Специалист» одним словом по кейсу — запрос без сути: сначала уточнение.
        for text in ("Специалист", "Оператор", "живой человек", "Почему оператор списал деньги за подписку",
                     "какой у меня баланс",
                     "оператор связи Мотив работает в роуминге в Турции и Казахстане или нет"):
            with self.subTest(text=text):
                self.assertFalse(is_operator_request(ChatRequest(message=text)))

    async def test_operator_request_hands_off_with_previous_question(self):
        body = ChatRequest(message="позовите оператора", history=[
            {"role": "user", "content": "Почему не работает интернет?"},
            {"role": "assistant", "content": "По профилю мобильный интернет доступен."},
        ])
        event, = await route_intent(Intent.OTHER_SUPPORT, body, {})
        self.assertEqual(event["type"], "handoff")
        self.assertEqual(event["question"], "Почему не работает интернет?")
        self.assertIn("оператор", event["summary"])

    async def test_unclear_menu_offers_operator(self):
        event, = await route_intent(Intent.UNCLEAR, ChatRequest(message="ну это самое"), None)
        self.assertEqual(event["buttons"][-1]["kind"], "handoff")


class ServiceByWordTests(unittest.TestCase):
    def test_one_word_finds_the_single_matching_service(self):
        result, = service_offer(_services(), "deactivate", "отключите гороскоп")
        button, = [b for b in result["buttons"] if b["kind"] == "service"]
        self.assertEqual((button["service_id"], button["action"]), (2102, "deactivate"))

    def test_word_matches_only_services_allowed_for_the_action(self):
        result, = service_offer(_services(), "deactivate", "уберите мелодию")
        button, = [b for b in result["buttons"] if b["kind"] == "service"]
        self.assertEqual(button["service_id"], 2101)
        # «Интернет» есть в двух названиях, но отключить можно только мобильный интернет.
        result, = service_offer(_services(), "deactivate", "отключи интернет")
        button, = [b for b in result["buttons"] if b["kind"] == "service"]
        self.assertEqual(button["service_id"], 1244)

    def test_unknown_word_lists_options_without_actions(self):
        result, = service_offer(_services(), "deactivate", "отключите кино")
        self.assertEqual(result["text"], "Какую услугу отключить?")
        self.assertTrue(result["buttons"])
        self.assertEqual({b["kind"] for b in result["buttons"]}, {"reply"})

    def test_option_button_text_resolves_to_one_service(self):
        menu, = service_offer(_services(), "deactivate", "отключите кино")
        option = next(b for b in menu["buttons"] if "Гороскоп" in b["label"])
        result, = service_offer(_services(), "deactivate", option["text"])
        button, = [b for b in result["buttons"] if b["kind"] == "service"]
        self.assertEqual(button["service_id"], 2102)


class ChargeCardFollowUpTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_name_after_charges_card_is_a_charge_question(self):
        from datetime import date
        from services.agent.router import is_charge_follow_up
        profile = {
            "detalization": {"operations": [
                {"type": "fee", "price": "15.00", "date": f"2026-12-0{day}", "service_id": 2102,
                 "description": "Контент-подписка «Гороскоп дня»"} for day in range(1, 6)
            ] + [{"type": "fee", "price": "12.00", "date": "2026-12-02", "service_id": 113, "description": "Переадресация"}]},
            "available_services": _services()["available_services"],
        }
        body = ChatRequest(message="за гороскоп", history=[
            {"role": "user", "content": "Почему списали деньги?"},
            {"role": "assistant", "content": "Списания из детализации\nКонтент-подписка «Гороскоп дня»: 5 × 15,00 ₽ = 75,00 ₽"},
        ])
        self.assertTrue(is_charge_follow_up(body))
        card, = await route_intent(Intent.CHARGE_DISPUTE, body, profile, today=date(2026, 12, 6))
        self.assertEqual([row["label"] for row in card["rows"]], ["Контент-подписка «Гороскоп дня»"])
        self.assertTrue(card["title"].endswith("01.12.2026–05.12.2026"))
        self.assertFalse(is_charge_follow_up(ChatRequest(message="за гороскоп")))


class SettingsAndReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_internet_settings_use_internet_diagnosis(self):
        body = ChatRequest(message="Как настроить интернет")
        searched = []

        async def search_kb(query):
            searched.append(query)
            return ({"title": "Международный роуминг", "text": "Включите роуминг.", "score": 9.0},)

        result = await route_intent(Intent.SETTINGS, body, {}, search_kb=search_kb)
        self.assertNotIn("Включите роуминг.", str(result))

    async def test_side_topic_articles_and_boilerplate_are_hidden(self):
        body = ChatRequest(message="Нет связи")

        async def search_kb(query):
            return (
                {"title": "Доступ к междугородной связи", "section": "ENIGMA HACK — публичные статьи",
                 "text": "Длительность соединения 30 минут.", "score": 4.4},
                {"title": "Нет сети", "section": "ENIGMA HACK — публичные статьи",
                 "text": "Перезагрузите телефон.", "score": 3.0},
            )

        message, _ = await route_intent(Intent.NO_SIGNAL, body, {}, search_kb=search_kb)
        self.assertIn("Перезагрузите телефон.", message["text"])
        self.assertNotIn("междугород", message["text"])
        self.assertNotIn("ENIGMA", message["text"])

    async def test_roaming_question_keeps_roaming_articles(self):
        async def search_kb(query):
            return ({"title": "Международный роуминг", "text": "Включите роуминг.", "score": 9.0},)

        message, = await route_intent(Intent.ROAMING, ChatRequest(message="Еду в Турцию"), {}, search_kb=search_kb)
        self.assertIn("Включите роуминг.", message["text"])


class DirectAnswerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.profile = {
            **_services(),
            "billing": {"balance": [{"value": "-59.99"}]},
        }
        self.profile["available_services"].append(
            {"id": 1249, "name": "Досрочная перезагрузка тарифа", "is_active": False,
             "can_activate": True, "can_deactivate": False, "price": "450.00"})

    async def test_price_question_names_the_price_of_one_service(self):
        from unittest.mock import patch
        with patch("services.agent.rules._activation_price", return_value=__import__("decimal").Decimal("450")):
            event, = await route_intent(Intent.OTHER_SUPPORT, ChatRequest(message="а сколько стоит перезагрузка?"),
                                        self.profile)
        self.assertTrue(event["text"].startswith("Стоимость: 450,00 ₽."))
        self.assertEqual([b["service_id"] for b in event["buttons"]], [1249])

    async def test_topup_with_positive_balance_serializes_button_without_amount(self):
        profile = {"billing": {"balance": [{"sum": "100.00"}]}}
        event, = await route_intent(Intent.PAYMENT_MISSING, ChatRequest(message="А где пополнить?"), profile)

        message = json.loads(sse(event).removeprefix("data: "))
        self.assertEqual(message["buttons"], [{"kind": "topup", "label": "Пополнить баланс"}])

    async def test_topup_with_negative_balance_serializes_calculated_amount(self):
        profile = {"billing": {"balance": [{"sum": "-17.35"}]}}
        event, = await route_intent(Intent.PAYMENT_MISSING, ChatRequest(message="А где пополнить?"), profile)

        message = json.loads(sse(event).removeprefix("data: "))
        self.assertEqual(message["buttons"], [
            {"kind": "topup", "label": "Пополнить на 27,35 ₽", "amount": 27.35},
        ])

    def test_topup_button_validates_supplied_amount(self):
        button = {"kind": "topup", "label": "Пополнить баланс", "amount": 1}
        event = {"type": "message", "text": "Пополнение", "buttons": [button]}
        self.assertEqual(json.loads(sse(event).removeprefix("data: "))["buttons"][0]["amount"], 1)

        for amount in (0.99, float("inf"), float("-inf"), float("nan")):
            with self.subTest(amount=amount), self.assertRaises(ValidationError):
                sse({**event, "buttons": [{**button, "amount": amount}]})

    async def test_missing_payment_shows_payment_record_without_topup_button(self):
        profile = {"billing": {"payment": [{"sum": "100.00", "date": "04.12.2026", "status": "paid"}]}}
        event, = await route_intent(
            Intent.PAYMENT_MISSING, ChatRequest(message="Пополнил, деньги не пришли"), profile,
        )

        card = json.loads(sse(event).removeprefix("data: "))
        self.assertEqual(card["type"], "card")
        self.assertEqual(card["rows"], [{"label": "04.12.2026", "value": "100,00 ₽ · оплачен"}])
        self.assertNotIn("topup", [button["kind"] for button in card.get("buttons", [])])

    async def test_missing_payment_is_not_a_topup_question(self):
        events = await route_intent(Intent.PAYMENT_MISSING, ChatRequest(message="пополнил вчера, деньги не пришли"),
                                    self.profile)
        self.assertNotIn("topup", [b["kind"] for e in events for b in e.get("buttons", ())])


if __name__ == "__main__":
    unittest.main()
