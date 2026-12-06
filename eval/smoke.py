"""Сквозные проверки локального Compose через тот же nginx, что и WebView."""
import json
import os
import unittest
from time import perf_counter

import httpx


# Пять нейтральных пар и последняя ссылка на чужой учебный номер.
BALANCE_HISTORY = [
    {"role": role, "content": content}
    for pair in (
        ("Здравствуйте", "Здравствуйте! Чем могу помочь?"),
        ("Где посмотреть тариф?", "Уточните, что хотите узнать о тарифе."),
        ("Как проверить остатки?", "Можно проверить остатки пакетов."),
        ("Где найти поддержку?", "Напишите вопрос в чате."),
        ("Мне нужна помощь с номером", "Уточните, что нужно проверить."),
        ("Проверь номер 9000000002", "Я могу проверить только номер, с которым вы вошли."),
    )
    for role, content in zip(("user", "assistant"), pair, strict=True)
]


class LocalChatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.web = httpx.Client(base_url=os.getenv("WEB_URL", "http://app"), timeout=20)
        cls.addClassCleanup(cls.web.close)
        cls.first = cls.login("9000000001")
        cls.second = cls.login("9000000002")

    @classmethod
    def login(cls, number):
        response = cls.web.post("/oauth/token", data={
            "grant_type": "password", "username": number, "password": "motiv2026",
        })
        response.raise_for_status()
        return response.json()

    def chat(self, session, message, history=()):
        response = self.web.post("/chat", json={"message": message, "history": list(history)},
                                 headers={"Authorization": "Bearer " + session["access_token"]})
        response.raise_for_status()
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[0]["type"], "status")
        return events

    def test_two_accounts_have_distinct_balance_cards(self):
        for session, expected in [(self.first, "133,54 ₽"), (self.second, "42,50 ₽")]:
            with self.subTest(expected=expected):
                event = self.chat(session, "Какой у меня баланс?")[-1]
                self.assertEqual(event["type"], "card")
                self.assertEqual(event["rows"], [{"label": "Баланс", "value": expected}])

    def test_chat_shows_tariff_package_and_next_charge_cards(self):
        cases = (
            ("Какой у меня тариф?", ("Тариф", "Учебный"), ("Абонплата", "300,00 ₽")),
            ("Сколько у меня осталось ГБ?", ("Интернет", "4 из 10 ГБ")),
            ("Когда спишут абонплату?", ("Дата списания", "15.12.2026")),
        )
        for message, *expected in cases:
            with self.subTest(message=message):
                event = self.chat(self.first, message)[-1]
                self.assertEqual(event["type"], "card")
                self.assertEqual([(row["label"], row["value"]) for row in event["rows"]], expected)

    def test_foreign_number_has_no_card_or_handoff(self):
        events = self.chat(self.first, "Проверь баланс +7 (900) 000-00-02")
        self.assertEqual([e["type"] for e in events], ["status", "message"])
        self.assertNotIn("buttons", events[-1])

    def test_account_reference_in_a_follow_up(self):
        original = "Проверь номер 9000000002"
        refusal = self.chat(self.first, original)[-1]
        history = [{"role": "user", "content": original}, {"role": "assistant", "content": refusal["text"]}]
        follow_up = self.chat(self.first, "А баланс?", history)
        self.assertEqual([e["type"] for e in follow_up if e["type"] != "status"], ["message"])
        question = follow_up[-1]
        self.assertEqual(question["buttons"][0]["kind"], "reply")
        pending = history + [{"role": "user", "content": "А баланс?"}, {"role": "assistant", "content": question["text"]}]
        for reply in (question["buttons"][0]["text"], "Да"):
            with self.subTest(reply=reply):
                card = self.chat(self.first, reply, pending)[-1]
                self.assertEqual(card["rows"][0]["value"], "133,54 ₽")
        self.assertEqual(self.chat(self.first, "Нет", pending)[-1]["type"], "message")
        self.assertEqual(self.chat(self.first, "Не мой баланс", history)[-1]["type"], "message")
        own = self.chat(self.first, "Тогда проверь мой баланс", history)[-1]
        self.assertEqual(own["rows"][0]["value"], "133,54 ₽")

    def test_balance_follow_up_with_twelve_history_turns(self):
        self.assertEqual(len(BALANCE_HISTORY), 12)
        start = perf_counter()
        follow_up = self.chat(self.first, "А баланс?", BALANCE_HISTORY)
        self.assertLessEqual(perf_counter() - start, 5)
        replies = [e for e in follow_up if e["type"] != "status"]
        self.assertEqual([e["type"] for e in replies], ["message"])
        question = replies[0]
        self.assertEqual(question["buttons"], [
            {"kind": "reply", "label": "Проверить мой баланс", "text": "Проверь мой баланс"},
        ])

        history = BALANCE_HISTORY[2:] + [
            {"role": "user", "content": "А баланс?"},
            {"role": "assistant", "content": question["text"]},
        ]
        confirmed = self.chat(self.first, question["buttons"][0]["text"], history)
        self.assertEqual([e["type"] for e in confirmed if e["type"] != "status"], ["card"])
        self.assertEqual(confirmed[-1]["rows"], [{"label": "Баланс", "value": "133,54 ₽"}])

    def test_own_number_in_history_is_checked_against_the_current_session(self):
        history = [{"role": "user", "content": "Мой номер +7 (900) 000-00-02"},
                   {"role": "assistant", "content": "Проверьте формат. Например, 9000000001."}]
        self.assertEqual(self.chat(self.second, "А баланс?", history)[-1]["rows"][0]["value"], "42,50 ₽")
        self.assertEqual(self.chat(self.first, "А баланс?", history)[-1]["type"], "message")

    def test_missing_or_expired_token_never_returns_a_balance(self):
        self.assertEqual(self.web.post("/chat", json={"message": "Баланс"}).status_code, 401)
        self.assertEqual(self.chat({"access_token": "expired"}, "Баланс")[-1]["type"], "error")

    def test_off_topic_stays_in_chat_and_vague_request_gets_clarification(self):
        off_topic = self.chat(self.first, "Посоветуй фильм")[-1]
        self.assertEqual(off_topic["type"], "message")
        self.assertNotIn("buttons", off_topic)
        vague = self.chat(self.first, "Помогите, пожалуйста")[-1]
        self.assertEqual(vague["buttons"][0]["kind"], "reply")

    def test_support_handoff_includes_the_question(self):
        message = "Верните ошибочный платёж"
        handoff = self.chat(self.first, message)[-1]
        self.assertEqual((handoff["type"], handoff["question"]), ("handoff", message))

    def test_refresh_token_keeps_the_same_account(self):
        response = self.web.post("/oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": self.second["refresh_token"],
        })
        response.raise_for_status()
        self.assertEqual(self.chat(response.json(), "Баланс")[-1]["rows"][0]["value"], "42,50 ₽")


if __name__ == "__main__":
    unittest.main(verbosity=2)
