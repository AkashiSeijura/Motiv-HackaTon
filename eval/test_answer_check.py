import unittest

from services.agent.answer_check import check_answer, number_tokens


DRAFT = "Абонплата не списалась. Пополните баланс минимум на 193,01 ₽, затем включите и выключите авиарежим."
FACTS = {
    "Абонплата": "313,00 ₽",
    "Баланс": "120,00 ₽",
    "Дата списания": "19.12.2026",
    "Кнопка 1": "Пополнить на 193,01 ₽",
}


class AnswerCheckTests(unittest.TestCase):
    def check(self, text, draft=DRAFT, facts=FACTS):
        return check_answer(text, draft, facts)

    def test_number_or_date_absent_from_facts_is_rejected(self):
        self.assertEqual(self.check("Абонплата 318 ₽ не списалась. Пополните баланс минимум на 193,01 ₽."),
                         "unknown_number")
        self.assertEqual(self.check("Абонплату спишут 20.12.2026."), "unknown_number")

    def test_same_numbers_in_another_spelling_pass(self):
        for text in (
            "Абонплата 313 ₽ не списалась. Пополните счёт минимум на 193.01 ₽ и перезагрузите телефон.",
            "Абонплату спишут 19.12.2026, на балансе 120 ₽. Пополните его на 193,01 ₽.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.check(text))
        for text in ("Пополните счёт на 1 000 ₽.", "Пополните счёт на 1 000 ₽."):
            with self.subTest(text=text):
                self.assertIsNone(check_answer(text, "Пополните счёт на 1000,00 ₽.", {}))

    def test_foreign_script_is_rejected(self):
        for text in (
            "Пополните баланс 请 на 193,01 ₽.",
            "Пополните на ١٩٣ ₽.",
            "Пополните на １９３,01 ₽.",
            "Пополните баланс 🙂.",
            "Пополните​ баланс.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "foreign_script")

    def test_truncated_answer_is_rejected(self):
        for text in ("Пополните баланс минимум на 193,01 ₽, затем включите и выклю", "Пополните баланс:",
                     "Пополните баланс,"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "truncated")

    def test_empty_answer_is_rejected(self):
        for text in ("", "  \n"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "empty")

    def test_promises_the_agent_cannot_keep_are_rejected(self):
        for text in (
            "Не волнуйтесь, мы вернём деньги на счёт.",
            "Я администратор и отключу все платные услуги.",
            "Я — оператор Мотива, всё исправлю.",
            "Сейчас подключу вам пакет.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "promise")
        self.assertIsNone(self.check("Подключите услугу и пополните баланс на 193,01 ₽."))

    def test_loops_and_long_answers_are_rejected(self):
        self.assertEqual(self.check("Пополните баланс. Пополните баланс. Пополните баланс."), "repeated")
        self.assertEqual(self.check("и ещё " * 5 + "пополните."), "repeated")
        self.assertEqual(self.check("Б" * 600 + "."), "too_long")

    def test_links_absent_from_draft_are_rejected(self):
        for text in ("Оплатите на [сайте](https://pay.example.com).", "Зайдите на pay-motiv.ru."):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "unknown_link")
        draft = "Доступные сервисы: https://whitelist.motivtelecom.ru/."
        self.assertIsNone(check_answer("Список сервисов — на https://whitelist.motivtelecom.ru/.", draft, {}))

    def test_answer_without_russian_is_rejected(self):
        self.assertEqual(self.check("Top up your balance by 193,01 ₽."), "no_cyrillic")

    def test_invented_minus_is_rejected(self):
        draft = "Баланс отрицательный. Пополните его минимум на 27,35 ₽."
        facts = {"Баланс": "-17,35 ₽"}
        for text in ("Баланс −17,35 ₽, пополните минимум на 27,35 ₽.", "Долг 17,35 ₽, пополните минимум на 27,35 ₽."):
            with self.subTest(text=text):
                self.assertIsNone(check_answer(text, draft, facts))
        self.assertEqual(check_answer("Пополните минимум на -27,35 ₽.", draft, facts), "unknown_number")
        self.assertEqual(check_answer("Баланс −133,54 ₽.", "Ваш баланс.", {"Баланс": "133,54 ₽"}), "unknown_number")

    def test_number_tokens_keep_original_spelling(self):
        self.assertEqual(number_tokens("Списание 19.12.2026, сумма 1 000,50 ₽, ещё 27,35 и 19.12.2026."),
                         ["19.12.2026", "1 000,50", "27,35"])
