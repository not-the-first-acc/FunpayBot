import unittest
from types import SimpleNamespace

from bot.funpay import FunPayAdapter, normalize_event


class FakeFields:
    def __init__(self):
        self.price = 10.0
        self.active = True
        self.renewed = False
    def renew_fields(self): self.renewed = True


class FakeAccount:
    def __init__(self):
        self.fields = FakeFields()
        self.saved = []
        self.raised = []
        self.sent = []
    def get_lot_fields(self, lot_id): return self.fields
    def save_lot(self, fields): self.saved.append(fields)
    def raise_lots(self, category_id, subcategories=None):
        self.raised.append((category_id, subcategories))
        return True
    def send_message(self, chat_id, text): self.sent.append((chat_id, text))
    def get_chat_by_name(self, name, make_request): return SimpleNamespace(id="chat-1")


class FunPayTests(unittest.IsolatedAsyncioTestCase):
    def test_normalize_new_order_fields(self):
        event = SimpleNamespace(type=SimpleNamespace(name="NEW_ORDER"), order=SimpleNamespace(
            id="123", status=SimpleNamespace(name="PAID"), lot_id=456,
            description="Valorant #1", buyer_username="buyer", price=250.0))
        kind, order = normalize_event(event)
        self.assertEqual(kind, "order")
        self.assertEqual(order["lot_id"], "456")
        self.assertEqual(order["buyer"], "buyer")
        self.assertEqual(order["price"], 250.0)

    def test_normalize_message_preserves_image_link(self):
        event = SimpleNamespace(type=SimpleNamespace(name="NEW_MESSAGE"), message=SimpleNamespace(
            chat_id="chat-1", author="buyer", author_id=23, text="", image_link="/lots/123.jpg"))
        kind, message = normalize_event(event)
        self.assertEqual(kind, "message")
        self.assertEqual(message["image_url"], "/lots/123.jpg")

    async def test_live_lot_methods_use_funpay_account_api(self):
        adapter = FunPayAdapter("key", 1, False)
        account = FakeAccount()
        adapter.account = account
        await adapter.set_lot_price("12", 45.5)
        await adapter.set_lot_active("12", False)
        self.assertEqual(account.fields.price, 45.5)
        self.assertFalse(account.fields.active)
        self.assertEqual(len(account.saved), 2)
        self.assertTrue(account.fields.renewed)

    async def test_bump_and_send_methods_forward_arguments(self):
        adapter = FunPayAdapter("key", 1, False)
        account = FakeAccount()
        adapter.account = account
        self.assertTrue(await adapter.raise_lots(8, [10, 11]))
        await adapter.send_message("chat-1", "Привет")
        await adapter.send_order_message("buyer", "Выдача")
        self.assertEqual(account.raised, [(8, [10, 11])])
        self.assertEqual(account.sent, [("chat-1", "Привет"), ("chat-1", "Выдача")])

    async def test_inspect_lot_link_parses_funpay_ids(self):
        adapter = FunPayAdapter("", 1, True)
        lot = await adapter.inspect_lot_url("https://funpay.com/lots/offerEdit?node=612&offer=32939245")
        self.assertEqual(lot["lot_id"], 32939245)
        self.assertEqual(lot["node_id"], 612)
        with self.assertRaises(ValueError):
            await adapter.inspect_lot_url("https://example.com/lots/offerEdit?node=612&offer=1")


if __name__ == "__main__":
    unittest.main()
