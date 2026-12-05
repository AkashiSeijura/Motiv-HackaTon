import unittest
from datetime import date

from contracts.chat import ChatRequest, Intent
from eval.test_real_profiles import PROFILES
from services.agent.router import is_charge_follow_up, route_intent
from services.nlu.main import local_intent


class ChargeSelectionRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_general_topics_show_full_billing_summary(self):
        profile = PROFILES["9000000011"]
        for message in ("Почему списали за подписки?", "Что за списания за декабрь?",
                        "Почему списали за интернет?"):
            with self.subTest(message=message):
                card, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message=message), profile,
                                           today=date(2026, 12, 5))
                self.assertEqual(card["type"], "card")
                self.assertEqual(card["rows"][-1], {"label": "Итого", "value": "1090,00 ₽"})

    async def test_named_service_and_local_fallback(self):
        message = "Зачем списывают за Гороскоп каждый день?"
        self.assertEqual(local_intent(message), Intent.CHARGE_DISPUTE)
        card, = await route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message=message), PROFILES["9000000011"],
                                   today=date(2026, 12, 5))
        self.assertEqual(card["type"], "card")
        self.assertEqual(card["rows"], [{"label": "Контент-подписка «Гороскоп дня»",
                                         "value": "7 × 15,00 ₽ = 105,00 ₽"}])

    async def test_all_after_clarification_clears_old_filters(self):
        profile = PROFILES["9000000011"]
        body = ChatRequest(message="Покажи все списания", history=[
            {"role": "user", "content": "Почему списали 15 рублей?"},
            {"role": "assistant", "content": "Уточните дату, сумму или название услуги, чтобы я мог выделить одно списание."},
        ])
        self.assertTrue(is_charge_follow_up(body))
        card, = await route_intent(Intent.CHARGE_DISPUTE, body, profile, today=date(2026, 12, 5))
        self.assertEqual(card["type"], "card")
        self.assertEqual(card["rows"][-1], {"label": "Итого", "value": "1090,00 ₽"})

    async def test_unknown_name_preserves_date_and_amount_filters(self):
        profile = {"detalization": {"operations": [
            {"date": "2026-12-05", "price": 10, "description": "Радио", "service_id": 1},
            {"date": "2026-12-04", "price": 20, "description": "Музыка", "service_id": 2},
        ]}}
        body = ChatRequest(message="Почему 05.12.2026 списали 10 рублей за «Неизвестная»?")
        card, = await route_intent(Intent.CHARGE_DISPUTE, body, profile, today=date(2026, 12, 5))
        self.assertEqual(card["rows"], [{"label": "Радио", "value": "10,00 ₽"}])
        missing = ChatRequest(message="Почему 05.12.2026 списали 99 рублей за «Неизвестная»?")
        event, = await route_intent(Intent.CHARGE_DISPUTE, missing, profile, today=date(2026, 12, 5))
        self.assertIn("не нашёл", event["text"])
