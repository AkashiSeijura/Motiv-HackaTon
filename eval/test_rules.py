from copy import deepcopy
import unittest
from decimal import Decimal

from services.agent.rules import (
    balance_card,
    charge_date_card,
    diagnose_internet,
    explain_charges,
    mentioned_numbers,
    quota_card,
    service_offer,
    tariff_card,
)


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


class BillingCardTests(unittest.TestCase):
    def test_tariff_uses_name_and_confirmed_monthly_fee(self):
        profile = internet_profile()
        profile["billing"]["tariff"] = {"tariffPlan": {"name": " Учебный "}}
        self.assertEqual(tariff_card(profile)["rows"], [
            {"label": "Тариф", "value": "Учебный"},
            {"label": "Абонплата", "value": "430,00 ₽"},
        ])
        profile["roaming"]["tariff"]["constructor"]["abon"] = 0
        self.assertEqual(tariff_card(profile)["rows"][-1]["value"], "0,00 ₽")
        del profile["roaming"]
        self.assertEqual(tariff_card(profile)["rows"], [{"label": "Тариф", "value": "Учебный"}])
        self.assertIsNone(tariff_card({"roaming": {"tariff": {"constructor": {"abon": 430}}}}))

    def test_quota_displays_known_buckets_separately_and_preserves_zero(self):
        profile = {"billing": {"resourcePack": [
            {"unit_name": "Гб", "volume": "2.50", "nominal": 10},
            {"unit_name": "Гб", "volume": "0.75", "name": "Дополнительный интернет"},
            {"unit_name": "Мин", "volume": 0, "nominal": 100},
            {"unit_name": "SMS", "volume": 10, "nominal": "NaN"},
            {"unit_name": "Гб", "volume": None},
            {"unit_name": "Неизвестно", "volume": 99},
        ]}}
        self.assertEqual(quota_card(profile)["rows"], [
            {"label": "Интернет", "value": "2,5 из 10 ГБ"},
            {"label": "Дополнительный интернет", "value": "0,75 ГБ"},
            {"label": "Минуты", "value": "0 из 100 мин"},
            {"label": "SMS", "value": "10 SMS"},
        ])
        self.assertIsNone(quota_card({"billing": {"resourcePack": []}}))

    def test_next_charge_date_uses_iso_then_tariff_date_and_never_uses_last_charge(self):
        plan = {"nextChargeDate": "21.12.2026", "lastChargeDate": "21.11.2026"}
        profile = {"billing": {"tariff": {"tariffPlan": plan}}, "roaming": {"charge_date": "2026-12-19"}}
        self.assertEqual(charge_date_card(profile)["rows"][0]["value"], "19.12.2026")
        profile["roaming"]["charge_date"] = "2026-02-31"
        self.assertEqual(charge_date_card(profile)["rows"][0]["value"], "21.12.2026")
        del plan["nextChargeDate"]
        self.assertIsNone(charge_date_card(profile))


class ServiceOfferTests(unittest.TestCase):
    def setUp(self):
        self.profile = {"available_services": [
            {"id": 1740, "name": "Пакет 3 ГБ", "can_activate": True, "price_rub": "230"},
            {"id": 510, "name": "Музыкальная подписка", "is_active": True, "can_deactivate": True},
            {"id": 520, "name": "Подписка на кино", "is_active": False, "can_deactivate": False},
            {"id": 2207, "name": "Период охлаждения", "is_active": True, "can_deactivate": True},
        ]}

    def test_offers_one_catalog_service_with_verified_activation_price(self):
        result, = service_offer(self.profile, "activate", "Подключите 3 гигабайта, пожалуйста")
        self.assertEqual(result["buttons"], [{
            "kind": "service", "label": "Подключить «Пакет 3 ГБ» за 230,00 ₽",
            "service_id": 1740, "action": "activate",
        }])
        self.assertIn("SMS", result["text"])
        self.profile["available_services"][0]["price_rub"] = None
        unavailable, = service_offer(self.profile, "activate", "Пакет 3 ГБ")
        self.assertEqual([b["kind"] for b in unavailable["buttons"]], ["handoff"])

    def test_deactivation_requires_active_service_and_catalog_permission(self):
        result, = service_offer(self.profile, "deactivate", "Отключите «Музыкальная подписка»")
        self.assertEqual(result["buttons"], [{
            "kind": "service", "label": "Отключить «Музыкальная подписка»",
            "service_id": 510, "action": "deactivate",
        }])
        for name in ("Подписка на кино", "Период охлаждения"):
            result, = service_offer(self.profile, "deactivate", name)
            self.assertEqual([b["kind"] for b in result["buttons"]], ["handoff"])
        self.profile["available_services"][1]["is_active"] = False
        result, = service_offer(self.profile, "deactivate", "Музыкальная подписка")
        self.assertEqual([b["kind"] for b in result["buttons"]], ["handoff"])

    def test_numeric_ambiguous_bulk_and_negated_hints_offer_no_action(self):
        cases = (
            ("activate", "Подключите 1740"),
            ("deactivate", None),
            ("deactivate", "Музыкальная подписка и Подписка на кино"),
            ("deactivate", "Отключите всё, включая Музыкальная подписка"),
            ("deactivate", "Не отключите Музыкальная подписка"),
        )
        for action, hint in cases:
            with self.subTest(hint=hint):
                result, = service_offer(self.profile, action, hint)
                self.assertNotIn("service", [button["kind"] for button in result.get("buttons", [])])

    def test_duplicate_catalog_code_cannot_point_to_another_service(self):
        self.profile["available_services"].insert(
            0, {"id": 510, "name": "Другая услуга", "is_active": True, "can_deactivate": True}
        )
        result, = service_offer(self.profile, "deactivate", "Музыкальная подписка")
        self.assertEqual([b["kind"] for b in result["buttons"]], ["handoff"])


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
        # Повторяющиеся списания одной услуги сворачиваются, крупные суммы сверху, в конце итог.
        self.assertEqual([row["value"] for row in event["rows"]],
                         ["120,10 ₽", "2 × 22,30 ₽ = 44,60 ₽", "5,00 ₽", "3,20 ₽", "2,00 ₽", "174,90 ₽"])
        self.assertEqual(event["rows"][-1]["label"], "Итого")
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


class ChargeGroupingTests(unittest.TestCase):
    def test_daily_subscriptions_are_grouped_and_offer_deactivation(self):
        operations = (
            [{"type": "fee", "price": 15, "service_id": 2102, "name": "Гороскоп дня"}] * 7
            + [{"type": "fee", "price": 3, "service_id": 2101, "name": "Мелодия вместо гудка"}] * 8
            + [{"type": "fee", "price": 313, "name": "Свой тариф"}] * 3
            + [{"type": "call", "price": 13, "name": "Звонок"}]
            + [{"type": "fee", "price": 12, "service_id": 113, "name": "Переадресация"}]
        )
        catalog = [
            {"id": 2102, "name": "Гороскоп дня", "is_active": True, "can_deactivate": True},
            {"id": 2101, "name": "Мелодия вместо гудка", "is_active": True, "can_deactivate": True},
            {"id": 113, "name": "Переадресация", "is_active": True, "can_deactivate": True},
        ]
        card = explain_charges({"detalization": {"operations": operations}, "available_services": catalog},
                               "Почему списали деньги?")
        self.assertEqual(card["rows"], [
            {"label": "Свой тариф", "value": "3 × 313,00 ₽ = 939,00 ₽"},
            {"label": "Гороскоп дня", "value": "7 × 15,00 ₽ = 105,00 ₽"},
            {"label": "Мелодия вместо гудка", "value": "8 × 3,00 ₽ = 24,00 ₽"},
            {"label": "Звонок", "value": "13,00 ₽"},
            {"label": "Переадресация", "value": "12,00 ₽"},
            {"label": "Итого", "value": "1093,00 ₽"},
        ])
        self.assertEqual([b.get("service_id") for b in card["buttons"]], [2102, 2101, 113, None])

