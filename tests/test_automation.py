import unittest

from bot.db import Database
from bot.plugins.automation import AutomationPlugin


class AutomationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        self.sent = []
        self.alerts = []
        async def send(chat_id, text): self.sent.append((chat_id, text))
        async def notify(buyer, chat_id, text): self.alerts.append((buyer, chat_id, text))
        self.plugin = AutomationPlugin(self.db, send, notify_help=notify)

    async def asyncTearDown(self):
        self.db.close()

    async def test_help_alerts_admin_callback_and_replies_to_buyer(self):
        await self.plugin.on_message({"text": " !HELP ", "chat_id": "users-1-2", "buyer": "Buyer"})
        self.assertEqual(self.alerts, [("Buyer", "users-1-2", "!HELP")])
        self.assertEqual(self.sent, [("users-1-2", "Сообщил продавцу. Он подключится к диалогу FunPay.")])
        self.assertEqual(self.db.one("SELECT value FROM stats WHERE key='help_requests'")["value"], 1)

    async def test_blank_message_reply_is_configurable(self):
        self.db.set_setting("auto_reply_text", "Привет")
        await self.plugin.on_message({"text": "   ", "chat_id": "chat-2", "buyer": "Buyer"})
        self.assertEqual(self.sent, [])
        self.db.set_setting("auto_reply_empty", "1")
        await self.plugin.on_message({"text": "   ", "chat_id": "chat-2", "buyer": "Buyer"})
        self.assertEqual(self.sent, [("chat-2", "Привет")])


if __name__ == "__main__":
    unittest.main()
