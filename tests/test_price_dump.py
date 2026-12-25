import unittest

from bot.db import Database
from bot.price_dump import price_dump_target, PriceDumpService


class PriceDumpTests(unittest.TestCase):
    def setUp(self):
        self.own = {"my-lot", "my-other-lot"}

    def test_non_first_lot_underprices_first_competitor(self):
        lots = [
            {"lot_id": "competitor-a", "price": 100.0},
            {"lot_id": "my-lot", "price": 120.0},
            {"lot_id": "my-other-lot", "price": 90.0},
            {"lot_id": "competitor-b", "price": 110.0},
        ]
        self.assertEqual(price_dump_target(120, "my-lot", lots, self.own, 1, 1, 10), 99.0)

    def test_first_lot_raises_when_gap_reaches_threshold(self):
        lots = [
            {"lot_id": "my-lot", "price": 80.0},
            {"lot_id": "competitor-a", "price": 100.0},
            {"lot_id": "my-other-lot", "price": 75.0},
            {"lot_id": "competitor-b", "price": 120.0},
        ]
        self.assertEqual(price_dump_target(80, "my-lot", lots, self.own, 1, 1, 10), 99.0)

    def test_first_lot_does_not_raise_for_small_gap(self):
        lots = [
            {"lot_id": "my-lot", "price": 95.0},
            {"lot_id": "competitor-a", "price": 100.0},
        ]
        self.assertIsNone(price_dump_target(95, "my-lot", lots, {"my-lot"}, 1, 1, 10))

    def test_floor_wins_over_undercut(self):
        lots = [
            {"lot_id": "competitor-a", "price": 1.5},
            {"lot_id": "my-lot", "price": 5.0},
        ]
        self.assertEqual(price_dump_target(5, "my-lot", lots, {"my-lot"}, 1, 1, 10), 1.0)


class PriceDumpServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_updates_funpay_and_sqlite_price(self):
        db = Database(":memory:")
        plugin_db = db
        from bot.plugins.valorant import ValorantPlugin
        plugin = ValorantPlugin(plugin_db)
        plugin.provision(1)
        db.execute("UPDATE valorant_accounts SET price=120 WHERE account_id=1")
        db.execute("UPDATE lots SET price=120,external_lot_id=1001,subcategory_id=612,active=1 WHERE lot_id='valorant-1'")
        updates = []
        async def snapshot(node_id):
            return ([{"lot_id": "other-1", "price": 100.0},
                     {"lot_id": "1001", "price": 120.0}], {"1001"})
        async def set_price(lot_id, price): updates.append((lot_id, price))
        service = PriceDumpService(db, snapshot, set_price)
        changes = await service.run_once()
        self.assertEqual(updates, [("1001", 99.0)])
        self.assertEqual(db.one("SELECT price FROM lots WHERE lot_id='valorant-1'")["price"], 99.0)
        self.assertEqual(len(changes), 1)
        await plugin.close()
        db.close()


if __name__ == "__main__":
    unittest.main()
