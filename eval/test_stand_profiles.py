import json
import unittest
from decimal import Decimal
from pathlib import Path

from services.agent.rules import diagnose_internet, explain_charges


PROFILES = json.loads((Path(__file__).resolve().parents[1] / "dev/stand/profiles.json").read_text("utf-8"))


class StandProfileTests(unittest.TestCase):
    def test_eight_internet_causes(self):
        for reason in range(1, 9):
            with self.subTest(reason=reason):
                result = diagnose_internet(PROFILES[str(9000000000 + reason)])
                expected = {3: Decimal("193.01"), 5: Decimal("27.35")}.get(reason)
                self.assertEqual((result.reason_id, result.top_up_min_rub), (reason, expected))

    def test_first_matching_cause_wins(self):
        for number, reason, amount in [("9000000009", 5, Decimal("12.70")), ("9000000010", 2, None)]:
            with self.subTest(number=number):
                result = diagnose_internet(PROFILES[number])
                self.assertEqual((result.reason_id, result.top_up_min_rub), (reason, amount))

    def test_subscription_charges(self):
        card = explain_charges(PROFILES["9000000011"], "Почему списали деньги?")
        self.assertEqual(card["rows"], [{"label": "Афиша", "value": "7,00 ₽"},
                                        {"label": "Новости", "value": "5,00 ₽"},
                                        {"label": "Итого", "value": "12,00 ₽"}])
