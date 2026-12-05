"""Регрессия на снимке профилей реального стенда (5 декабря, абоненты 9000000001–9000000011).

Снимок сокращён до полей, которые читают правила. Ожидания сверены вручную с регламентом кейса
и с ответами агента на реальном стенде.
"""
import asyncio
import json
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from contracts.chat import ChatRequest, Intent
from services.agent import rules
from services.agent.router import route_intent

PROFILES = json.loads((Path(__file__).with_name("data") / "stand_profiles_real.json").read_text("utf-8"),
                      parse_float=Decimal)
EXPECTED = {
    "9000000001": (1, None), "9000000002": (2, None), "9000000003": (3, Decimal("193.01")),
    "9000000004": (4, None), "9000000005": (5, Decimal("60.00")), "9000000006": (6, None),
    "9000000007": (7, None), "9000000008": (8, None),
    "9000000009": (5, Decimal("97.50")), "9000000010": (2, None),
}


class RealStandProfileTests(unittest.TestCase):
    def test_internet_causes_and_amounts(self):
        for number, expected in EXPECTED.items():
            with self.subTest(number=number):
                self.assertEqual(rules.internet_cause(PROFILES[number]), expected)

    def test_buttons_for_each_cause(self):
        kinds = {
            number: [(b["kind"], b.get("service_id"), b.get("amount"))
                     for b in rules.diagnose_internet(PROFILES[number]).event["buttons"]]
            for number in EXPECTED
        }
        self.assertIn(("topup", None, Decimal("193.01")), kinds["9000000003"])
        self.assertEqual([k[1] for k in kinds["9000000004"]], [1249, 1740])
        self.assertIn(("topup", None, Decimal("60.00")), kinds["9000000005"])
        self.assertIn(("service", 1244, None), kinds["9000000006"])
        self.assertIn(("service", 2027, None), kinds["9000000007"])
        self.assertIn(("topup", None, Decimal("97.50")), kinds["9000000009"])
        self.assertNotIn("ссылку из SMS", rules.diagnose_internet(PROFILES["9000000002"]).event["text"])

    def test_tariff_restart_price_equals_monthly_fee(self):
        labels = [b["label"] for b in rules.diagnose_internet(PROFILES["9000000004"]).event["buttons"]]
        self.assertIn("Перезагрузить тариф за 450,00 ₽", labels)

    def test_subscriber_with_subscriptions_gets_grouped_charges(self):
        events = asyncio.run(route_intent(Intent.CHARGE_DISPUTE, ChatRequest(message="Почему списали деньги?"),
                                          PROFILES["9000000011"], today=date(2026, 12, 5)))
        card = next(event for event in events if event["type"] == "card")
        rows = {row["label"]: row["value"] for row in card["rows"]}
        self.assertEqual(rows["Контент-подписка «Гороскоп дня»"], "7 × 15,00 ₽ = 105,00 ₽")
        self.assertEqual(rows["Итого"], "1090,00 ₽")
        disable = [b["service_id"] for b in card["buttons"] if b["kind"] == "service"]
        self.assertEqual(disable, [2102, 2101, 113])

    def test_payment_dates_from_stand_format(self):
        card, = rules.payment_status(PROFILES["9000000001"])
        self.assertEqual([row["label"] for row in card["rows"]], ["17.11.2026", "19.10.2026"])
