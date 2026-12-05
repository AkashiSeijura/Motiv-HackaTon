from copy import deepcopy
import unittest
from decimal import Decimal

from services.agent.rules import balance_card, diagnose_internet, explain_charges, mentioned_numbers


def internet_profile():
    return {
        "regional_restriction": False,
        "billing": {
            "balance": [{"sum": "100.50"}],
            "resourcePack": [{"unit_name": "Гб", "volume": "5"}],
            "services": {"service": [{"id": 1244}], "ownTariffService": []},
        },
        "roaming": {"tariff": {"constructor": {"abon": "430"}}, "charge_date": "2026-12-19"},
        "available_services": [
            {"id": 1244, "can_activate": True, "price_rub": 0},
            {"id": 1249, "can_activate": True, "price_rub": "430"},
            {"id": 1740, "name": "3 ГБ", "can_activate": True, "price_rub": "230"},
            {"id": 2027, "can_deactivate": True, "is_active": True},
        ],
    }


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


class InternetRulesTests(unittest.TestCase):
    def test_selects_first_of_all_eight_reasons(self):
        healthy = internet_profile()
        restricted = deepcopy(healthy)
        restricted["regional_restriction"] = True
        restricted["billing"]["services"]["service"].append({"id": 2207})
        cooldown = deepcopy(healthy)
        cooldown["billing"]["services"]["ownTariffService"] = [{"id": 2208}]
        cooldown["billing"]["resourcePack"][0]["volume"] = 0
        package = deepcopy(healthy)
        package["billing"]["resourcePack"][0]["volume"] = 0
        fee = deepcopy(package)
        fee["roaming"]["status_id"] = 3
        debt = deepcopy(healthy)
        debt["billing"]["balance"] = [{"sum": "-37.40"}]
        debt["billing"]["services"]["service"] = []
        mobile = deepcopy(healthy)
        mobile["billing"]["services"]["service"] = []
        accessible = deepcopy(healthy)
        accessible["billing"]["services"]["service"].append({"id": 2027})

        for expected, profile in enumerate((restricted, cooldown, fee, package, debt, mobile, accessible, healthy), 1):
            with self.subTest(reason=expected):
                result = diagnose_internet(profile)
                self.assertEqual(result.reason_id, expected)
                self.assertTrue(result.checked)
        self.assertEqual(diagnose_internet(fee).top_up_min_rub, Decimal("329.51"))
        self.assertEqual(diagnose_internet(debt).event["buttons"][0]["amount"], Decimal("47.40"))
        self.assertEqual(diagnose_internet(mobile).event["buttons"][0]["service_id"], 1244)
        self.assertEqual(diagnose_internet(accessible).event["buttons"][0]["action"], "deactivate")

    def test_exhausted_package_offers_only_available_options_at_stand_prices(self):
        profile = internet_profile()
        profile["billing"]["resourcePack"][0]["volume"] = 0
        event = diagnose_internet(profile).event
        self.assertEqual([(b["service_id"], b["label"]) for b in event["buttons"]], [
            (1249, "Перезагрузить тариф за 430,00 ₽"), (1740, "Подключить «3 ГБ» за 230,00 ₽"),
        ])
        self.assertIn("19.12.2026", event["text"])
        profile["available_services"][1]["price_rub"] = "500"
        profile["available_services"][2]["can_activate"] = False
        self.assertEqual([b["kind"] for b in diagnose_internet(profile).event["buttons"]], ["handoff"])

    def test_sums_internet_buckets_and_requires_a_known_volume(self):
        profile = internet_profile()
        profile["billing"]["resourcePack"].append({"unit_name": "Гб", "volume": 0})
        self.assertEqual(diagnose_internet(profile).reason_id, 8)
        profile["billing"]["resourcePack"] = [{"unit_name": "Мин", "volume": 20}]
        self.assertIsNone(diagnose_internet(profile).reason_id)

    def test_reports_apn_from_kb_with_operator_context(self):
        question = "Не работает интернет"
        articles = ({"text": "Точка доступа (APN): inet.ycc.ru"},)
        result = diagnose_internet(internet_profile(), question, apn_articles=articles)
        self.assertIn("inet.ycc.ru", result.event["text"])
        button = result.event["buttons"][0]
        self.assertEqual((button["kind"], button["question"]), ("handoff", question))
        self.assertEqual(button["checked"], list(result.checked))
        self.assertIn("inet.ycc.ru", button["summary"])
        other = ({"text": "APN для режима MMS"}, {"text": "APN: mms.ycc.ru"})
        fallback = diagnose_internet(internet_profile(), question, apn_articles=articles + other)
        self.assertNotIn("ycc.ru", fallback.event["text"])
        self.assertEqual(fallback.event["buttons"][0]["kind"], "handoff")


class ChargeRulesTests(unittest.TestCase):
    def test_lists_verified_charges_and_only_offers_charged_active_services(self):
        profile = {
            "detalization": {"operations": [
                {"type": "fee", "price": "120.10"},
                {"type": "call", "price": "3.20"},
                {"type": "fee", "price": "22.30", "service_id": 510, "description": "Подписка"},
                {"type": "fee", "price": "22.30", "service_id": 510},
                {"type": "sms", "price": 0},
                {"type": "fee", "price": "2", "service_id": 511},
                {"type": "fee", "price": "5", "service_id": 2207},
            ]},
            "available_services": [
                {"id": 510, "name": "Подписка", "is_active": True, "can_deactivate": True},
                {"id": 511, "is_active": False, "can_deactivate": True},
                {"id": 512, "is_active": True, "can_deactivate": True},
                {"id": 2207, "is_active": True, "can_deactivate": True},
            ],
        }
        event = explain_charges(profile, "За что списали деньги?")
        self.assertEqual(event["type"], "card")
        self.assertEqual([row["value"] for row in event["rows"]],
                         ["120,10 ₽", "3,20 ₽", "22,30 ₽", "22,30 ₽", "2,00 ₽", "5,00 ₽"])
        self.assertEqual(event["rows"][0]["label"], "Абонплата")
        self.assertEqual(event["buttons"][0],
                         {"kind": "service", "label": "Отключить «Подписка»", "service_id": 510, "action": "deactivate"})
        self.assertEqual([b["kind"] for b in event["buttons"]], ["service", "handoff"])

    def test_refund_goes_to_operator_and_missing_prices_are_never_invented(self):
        profile = {"detalization": {"operations": [{"type": "fee", "price": "NaN"}]}}
        question = "Верните ошибочный платёж"
        event = explain_charges(profile, question)
        self.assertEqual((event["type"], event["question"]), ("handoff", question))
        unknown = explain_charges(profile, "Почему списали?")
        self.assertEqual(unknown["type"], "message")
        self.assertEqual([b["kind"] for b in unknown["buttons"]], ["handoff"])
