import unittest
from unittest.mock import patch

from bot.db import Database
from bot.plugins.valorant import ValorantPlugin


class Api:
    def __init__(self, result=True):
        self.result = result
        self.calls = 0

    async def revoke_sessions(self, account_id):
        self.calls += 1
        return self.result


class ValorantTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")

    async def asyncTearDown(self):
        self.db.close()

    async def test_paid_order_reserves_account_and_deactivates_lot(self):
        plugin = ValorantPlugin(self.db, rental_seconds=14400)
        plugin.provision(10)
        await plugin.on_order_paid({"order_id": "O-1", "lot_id": "valorant-1", "buyer": "buyer"})
        row = self.db.one("SELECT status,order_id,buyer FROM valorant_accounts WHERE account_id=1")
        lot = self.db.one("SELECT active FROM lots WHERE lot_id='valorant-1'")
        self.assertEqual(tuple(row), ("reserved", "O-1", "buyer"))
        self.assertEqual(lot["active"], 0)
        await plugin.close()

    async def test_paid_order_matches_funpay_description_and_delivers_message(self):
        toggles, deliveries = [], []
        async def toggle(lot_id, active): toggles.append((lot_id, active))
        async def deliver(buyer, text): deliveries.append((buyer, text))
        plugin = ValorantPlugin(self.db, rental_seconds=14400, lot_toggle=toggle, deliver=deliver)
        plugin.provision(1)
        self.db.execute("UPDATE lots SET external_lot_id=55001,order_match='Valorant VIP #1',delivery_text='Инструкция' WHERE lot_id='valorant-1'")
        await plugin.on_order_paid({"order_id": "O-2", "description": "Valorant VIP #1 | EU", "buyer": "buyer"})
        self.assertEqual(toggles, [("55001", False)])
        self.assertEqual(deliveries, [("buyer", "Инструкция")])
        await plugin.close()

    async def test_duplicate_order_does_not_reserve_second_account(self):
        plugin = ValorantPlugin(self.db)
        plugin.provision(2)
        order = {"order_id": "O-1", "lot_id": "valorant-1", "buyer": "buyer"}
        await plugin.on_order_paid(order)
        await plugin.on_order_paid(order)
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM valorant_accounts WHERE status='reserved'")["n"], 1)
        await plugin.close()

    async def test_lot_reactivates_only_after_confirmed_session_revoke(self):
        api = Api(True)
        plugin = ValorantPlugin(self.db, api=api)
        plugin.provision(1)
        await plugin.on_order_paid({"order_id": "O-1", "lot_id": "valorant-1", "buyer": "buyer"})
        await plugin._expire(1)
        self.assertEqual(api.calls, 1)
        self.assertEqual(self.db.one("SELECT status FROM valorant_accounts WHERE account_id=1")["status"], "available")
        self.assertEqual(self.db.one("SELECT active FROM lots WHERE lot_id='valorant-1'")["active"], 1)
        await plugin.close()

    async def test_revoke_failure_keeps_lot_disabled_and_alerts_admin(self):
        alerts = []
        async def notify(text): alerts.append(text)
        plugin = ValorantPlugin(self.db, api=Api(False), notify_admin=notify)
        plugin.provision(1)
        await plugin.on_order_paid({"order_id": "O-1", "lot_id": "valorant-1", "buyer": "buyer"})
        await plugin._expire(1)
        self.assertEqual(self.db.one("SELECT status FROM valorant_accounts WHERE account_id=1")["status"], "error")
        self.assertEqual(self.db.one("SELECT active FROM lots WHERE lot_id='valorant-1'")["active"], 0)
        self.assertTrue(alerts)
        await plugin.close()

    async def test_restore_timers_schedules_persisted_rentals(self):
        plugin = ValorantPlugin(self.db)
        plugin.provision(1)
        self.db.execute("UPDATE valorant_accounts SET status='reserved',rented_until=9999999999 WHERE account_id=1")
        plugin.restore_timers()
        self.assertIn(1, plugin._tasks)
        await plugin.close()

    async def test_cannot_manually_enable_reserved_lot(self):
        plugin = ValorantPlugin(self.db)
        plugin.provision(1)
        self.db.execute("UPDATE valorant_accounts SET status='reserved' WHERE account_id=1")
        with self.assertRaises(ValueError):
            plugin.set_active(1, True)
        await plugin.close()

    async def test_auto_dump_price_is_clamped_to_configured_floor(self):
        applied = []
        async def set_price(lot_id, price): applied.append((lot_id, price))
        plugin = ValorantPlugin(self.db, lot_price=set_price)
        plugin.provision(1)
        self.db.execute("UPDATE lots SET external_lot_id=5001 WHERE lot_id='valorant-1'")
        self.db.set_setting("auto_dump_min_price", "1.00")
        result = await plugin.apply_auto_dump_price(1, 0.25)
        self.assertEqual(result, 1.0)
        self.assertEqual(applied, [("5001", 1.0)])
        await plugin.close()

    async def test_qr_command_prompts_in_funpay_then_forwards_followup_image(self):
        sent_chat, sent_admin, downloaded = [], [], []
        async def send_chat(chat_id, text): sent_chat.append((chat_id, text))
        async def download(url):
            downloaded.append(url)
            return b"screenshot"
        async def send_admin(account_id, buyer, link, image): sent_admin.append((account_id, buyer, link, image))
        plugin = ValorantPlugin(self.db, send_chat=send_chat, download_image=download,
                                send_qr_to_admin=send_admin)
        plugin.provision(1)
        await plugin.on_order_paid({"order_id": "O-QR", "lot_id": "valorant-1", "buyer": "buyer"})
        with patch("bot.qr_image.extract_qr_crop", return_value=b"cropped-png"):
            await plugin.on_message({"chat_id": "chat-qr", "buyer": "buyer", "text": "!qr"})
            await plugin.on_message({"chat_id": "chat-qr", "buyer": "buyer", "text": "", "image_url": "https://funpay.com/qr.png"})
        self.assertEqual(sent_chat[0], ("chat-qr", "Пришлите ТОЛЬКО QR код авторизации в Riot Client"))
        self.assertEqual(downloaded, ["https://funpay.com/qr.png"])
        self.assertEqual(sent_admin, [(1, "buyer", "https://funpay.com/chat/?node=chat-qr", b"cropped-png")])
        self.assertEqual(self.db.one("SELECT status FROM qr_requests WHERE chat_id='chat-qr'")["status"], "received")
        await plugin.close()


if __name__ == "__main__":
    unittest.main()
