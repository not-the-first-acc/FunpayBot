"""Расчёт и выполнение автоценовой корректировки по позиции в выдаче FunPay."""
import logging
from typing import Any, Awaitable, Callable

from bot.db import Database

log = logging.getLogger(__name__)
SetPrice = Callable[[str, float], Awaitable[None]]
MarketSnapshot = Callable[[int], Awaitable[tuple[list[dict[str, Any]], set[str]]]]


def price_dump_target(current_price: float, lot_id: str,
                      ordered_lots: list[dict[str, Any]], own_lot_ids: set[str],
                      floor: float, undercut: float = 1.0,
                      raise_threshold_percent: float = 10.0) -> float | None:
    """Вернёт новую цену или None. Список должен быть в порядке отображения FunPay."""
    lot_id = str(lot_id)
    current_price, floor = float(current_price), float(floor)
    if current_price < floor:
        return round(floor, 2)
    # Другие лоты того же продавца не считаются конкурентами; целевой лот сохраняется.
    ranked = [lot for lot in ordered_lots
              if str(lot["lot_id"]) == lot_id or str(lot["lot_id"]) not in own_lot_ids]
    position = next((index for index, lot in enumerate(ranked)
                     if str(lot["lot_id"]) == lot_id), None)
    if position is None:
        return None
    competitors = [lot for lot in ranked
                   if str(lot["lot_id"]) not in own_lot_ids and str(lot["lot_id"]) != lot_id]
    if not competitors:
        return max(float(current_price), float(floor)) if current_price < floor else None

    if position > 0:
        # Не первый: пробуем обойти первого конкурента по цене, соблюдая пол.
        candidate = max(float(floor), float(competitors[0]["price"]) - float(undercut))
        if candidate < current_price - 0.009 or current_price < floor:
            return round(candidate, 2)
        return None

    # Уже первый. Если отрыв от следующего продавца достиг порога, поднимаемся
    # до цены на undercut ниже него, не превышая её.
    if not competitors:
        return None
    second_price = float(competitors[0]["price"])
    gap_percent = ((second_price - float(current_price)) / second_price * 100) if second_price > 0 else 0
    if gap_percent < float(raise_threshold_percent):
        return None
    candidate = round(second_price - float(undercut), 2)
    if candidate <= current_price or candidate < floor or candidate >= second_price:
        return None
    return candidate


class PriceDumpService:
    def __init__(self, db: Database, market_snapshot: MarketSnapshot, set_price: SetPrice):
        self.db, self.market_snapshot, self.set_price = db, market_snapshot, set_price

    async def run_once(self) -> list[str]:
        floor = max(0.01, float(self.db.get_setting("auto_dump_min_price", "1.00")))
        undercut = max(0.01, float(self.db.get_setting("auto_dump_undercut", "1.00")))
        threshold = max(0.0, float(self.db.get_setting("auto_dump_raise_threshold_percent", "10")))
        rows = self.db.all("SELECT a.account_id,a.price,l.lot_id,l.external_lot_id,l.subcategory_id "
                           "FROM valorant_accounts a JOIN lots l USING(lot_id) "
                           "WHERE l.active=1 AND l.external_lot_id IS NOT NULL AND l.subcategory_id IS NOT NULL "
                           "AND a.status='available' ORDER BY a.account_id")
        by_subcategory: dict[int, list[Any]] = {}
        for row in rows:
            by_subcategory.setdefault(int(row["subcategory_id"]), []).append(row)

        changed: list[str] = []
        for subcategory_id, own_rows in by_subcategory.items():
            ordered, own_lot_ids = await self.market_snapshot(subcategory_id)
            market_prices = {str(lot["lot_id"]): float(lot["price"]) for lot in ordered}
            for row in own_rows:
                external_lot_id = str(row["external_lot_id"])
                current_price = market_prices.get(external_lot_id)
                if current_price is None:
                    log.warning("Linked FunPay lot %s is absent from market snapshot; skipping price dump",
                                external_lot_id)
                    continue
                if abs(current_price - float(row["price"])) >= 0.01:
                    self.db.execute("UPDATE valorant_accounts SET price=? WHERE account_id=?",
                                    (current_price, row["account_id"]))
                    self.db.execute("UPDATE lots SET price=? WHERE lot_id=?",
                                    (current_price, row["lot_id"]))
                target = price_dump_target(current_price, external_lot_id,
                                           ordered, own_lot_ids, floor, undercut, threshold)
                if target is None or abs(target - current_price) < 0.01:
                    continue
                await self.set_price(external_lot_id, target)
                self.db.execute("UPDATE valorant_accounts SET price=? WHERE account_id=?", (target, row["account_id"]))
                self.db.execute("UPDATE lots SET price=? WHERE lot_id=?", (target, row["lot_id"]))
                direction = "поднята" if target > current_price else "снижена"
                details = f"account={row['account_id']} lot={external_lot_id} {current_price}->{target}"
                self.db.log("INFO", "auto_dump_price_changed", details)
                changed.append(f"#{row['account_id']}: {current_price:.2f} → {target:.2f} ₽ ({direction})")
        return changed
