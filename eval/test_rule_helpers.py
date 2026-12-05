import unittest
from copy import deepcopy
from decimal import Decimal

from contracts.events import sse
from eval.test_stand_profiles import PROFILES
from services.agent.rules import diagnose_internet, internet_cause, negative_balance_topup, payment_status


class RuleHelperTests(unittest.TestCase):
    def test_internet_cause_on_all_ten_profiles(self):
        expected = {
            1: (1, None),
            2: (2, None),
            3: (3, Decimal("193.01")),
            4: (4, None),
            5: (5, Decimal("27.35")),
            6: (6, None),
            7: (7, None),
            8: (8, None),
            9: (5, Decimal("12.70")),
            10: (2, None),
        }
        for number, result in expected.items():
            with self.subTest(profile=number):
                self.assertEqual(internet_cause(PROFILES[str(9000000000 + number)]), result)
        with self.assertRaises(ValueError):
            internet_cause({})

    def test_topup_is_only_for_negative_balance(self):
        for balance, expected in (("25", None), ("0", None), ("-2.70", Decimal("12.70"))):
            with self.subTest(balance=balance):
                profile = {"billing": {"balance": [{"sum": balance}]}}
                self.assertEqual(negative_balance_topup(profile), expected)

    def test_reason_five_uses_the_same_rounded_amount_as_the_helper(self):
        profile = deepcopy(PROFILES["9000000005"])
        profile["billing"]["balance"] = [{"sum": "10.00"}, {"sum": "-13.141"}]
        minimum = negative_balance_topup(profile)
        diagnosis = diagnose_internet(profile)
        self.assertEqual(minimum, Decimal("13.15"))
        self.assertEqual((diagnosis.reason_id, diagnosis.top_up_min_rub), (5, minimum))
        self.assertEqual(diagnosis.event["buttons"][0]["amount"], minimum)

    def test_empty_payment_history_explains_then_hands_off(self):
        events = payment_status({"billing": {"payment": []}})
        self.assertEqual([event["type"] for event in events], ["message", "handoff"])
        self.assertIn("история платежей", events[1]["checked"])
        for event in events:
            sse(event)

    def test_payments_support_different_date_formats_and_show_latest_first(self):
        profile = {"billing": {"payment": [
            {"sum": "15.00", "date": "02.12.2026", "status": "paid"},
            {"amount_rub": "30.50", "at": "2026-12-05T14:00:00+05:00", "status": "pending"},
            {"amount": 20, "paymentDate": "04.12.2026 09:00:00"},
        ]}}
        card, = payment_status(profile)
        self.assertEqual(card["type"], "card")
        self.assertEqual(card["rows"], [
            {"label": "05.12.2026", "value": "30,50 ₽ · в обработке"},
            {"label": "04.12.2026", "value": "20,00 ₽"},
            {"label": "02.12.2026", "value": "15,00 ₽ · оплачен"},
        ])
        sse(card)

    def test_cooldown_supports_a_supplied_verification_link(self):
        url = "https://example.test/verification"
        diagnosis = diagnose_internet(PROFILES["9000000002"], captcha_url=url)
        self.assertEqual(diagnosis.reason_id, 2)
        self.assertEqual(diagnosis.event["buttons"], [{"kind": "link", "label": "Пройти проверку", "url": url}])
        sse(diagnosis.event)
