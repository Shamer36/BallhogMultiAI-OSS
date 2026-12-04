import json
import unittest

from server import route


def group(*recipients, **extra):
    return {"chat_id": "group", "message_id": "original", "text": "Проверь идею", "members": ["gpt", "gemini"],
            "recipients": list(recipients), "allow_delegation": True, **extra}


class GroupMentionTests(unittest.TestCase):
    providers = {"gpt": None, "gemini": None}

    def test_natural_mention_passes_the_calling_agents_message(self):
        def respond(agent, _, instruction, messages):
            if agent == "gemini":
                return "@chatgpt, проверь аргумент.\n[[explanation]]Пояснение.[[/explanation]]"
            payload = json.loads(messages[0]["content"])
            self.assertEqual(payload["handoff_message"]["author"], "gemini")
            self.assertIn("проверь аргумент", payload["handoff_message"]["text"])
            return "Проверено"

        for recipients in (("gemini",), ("gemini", "gpt")):
            with self.subTest(recipients=recipients):
                replies = route(group(*recipients), self.providers, {}, complete=respond)["messages"]
                self.assertEqual([reply["author"] for reply in replies], ["gemini", "gpt"])
                self.assertEqual(replies[0]["text"].count("@chatgpt"), 1)
                self.assertEqual(replies[1]["reply_to"], replies[0]["id"])

    def test_one_followup_if_chatgpt_already_answered_and_retry_reuses_all_replies(self):
        seen = []

        def respond(agent, *_):
            seen.append(agent)
            return "Готов" if agent == "gpt" else "@chatgpt, нужна проверка"

        def followup(agent, _, instruction, messages):
            self.assertEqual(agent, "gpt")
            self.assertIn("handoff_message", instruction)
            seen.append("followup")
            return "Проверено. @gemini, перепроверь."

        data, saved = group("gpt", "gemini"), {}
        turn = route(data, self.providers, saved, complete=respond, complete_followup=followup)
        self.assertEqual(seen, ["gpt", "gemini", "followup"])
        replies = turn["messages"]
        self.assertEqual(replies[2]["reply_to"], replies[1]["id"])
        self.assertEqual(turn, route(data, self.providers, saved, complete=respond, complete_followup=followup))
        self.assertEqual(seen, ["gpt", "gemini", "followup"])

    def test_code_quotes_external_links_and_targeted_replies_do_not_call_other_agents(self):
        def examples(*_):
            return ("Примеры: `@chatgpt`, user@chatgpt.test, https://example.org/@chatgpt\n"
                    "> @chatgpt, привет\n```\n@chatgpt\n```\n"
                    "[[explanation]]@chatgpt[[/explanation]]")

        self.assertEqual(len(route(group("gemini"), self.providers, {}, complete=examples)["messages"]), 1)
        data = group("gemini", reply_to="previous", history=[{"id": "previous", "author": "gemini", "text": "Ответ"}])
        self.assertEqual(len(route(data, self.providers, {}, complete=lambda *_: "@chatgpt, проверь")["messages"]), 1)
