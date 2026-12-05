import unittest
from decimal import Decimal

from services.agent.rules import balance_card, mentioned_numbers


class RuleTests(unittest.TestCase):
    def test_balance_is_the_sum_of_all_accounts(self):
        profile = {"billing": {"balance": [{"sum": "125.01"}, {"sum": Decimal("-8.32")}]}}
        self.assertEqual(balance_card(profile)["rows"], [{"label": "Баланс", "value": "116,69 ₽"}])

    def test_incomplete_balance_is_unknown_and_zero_is_valid(self):
        for balances in ([], [{}], [{"sum": "NaN"}], [{"sum": "1"}, {"sum": None}]):
            with self.subTest(balances=balances):
                self.assertIsNone(balance_card({"billing": {"balance": balances}}))
        self.assertEqual(balance_card({"billing": {"balance": [{"sum": 0}]}})["rows"][0]["value"], "0,00 ₽")

    def test_phone_formats_use_the_same_subscriber_identity(self):
        self.assertEqual(
            mentioned_numbers("Мой +7 (900) 000-00-01 и ещё 8 900 000 00 02"),
            {"9000000001", "9000000002"},
        )
        self.assertEqual(mentioned_numbers("Сумма 120,50 ₽"), set())
