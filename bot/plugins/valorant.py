import asyncio
import time
from typing import Any, Awaitable, Callable

from bot.db import Database
from bot.funpay import chat_url
from bot.waydroid_qr import WaydroidQRApprover

Notify = Callable[[str], Awaitable[None]]
LotToggle = Callable[[str, bool], Awaitable[None]]
Deliver = Callable[[str, str], Awaitable[None]]
LotPrice = Callable[[str, float], Awaitable[None]]
SendChat = Callable[[str, str], Awaitable[None]]
DownloadImage = Callable[[str], Awaitable[bytes]]
SendQRToAdmin = Callable[[int, str, str, bytes], Awaitable[None]]


class RiotAccessAPI:
    """Намеренные заглушки. Тут нет входа, обхода защиты или работы с Riot-сессиями."""
    async def request_qr(self, account_id: int) -> str:
        raise NotImplementedError("QR API не подключён: требуется официальный и безопасный провайдер.")

    async def change_password(self, account_id: int, new_password: str) -> None:
        raise NotImplementedError("API смены пароля не подключён.")

    async def revoke_sessions(self, account_id: int) -> bool:
        raise NotImplementedError("API отзыва сессий не подключён.")


class ValorantPlugin:
    name = "valorant"
    NOTICES = (30 * 60, 10 * 60, 5 * 60)

    def __init__(self, db: Database, rental_seconds: int = 4 * 3600,
                 notify_admin: Notify | None = None, api: RiotAccessAPI | None = None,
                 lot_toggle: LotToggle | None = None, deliver: Deliver | None = None,
                 lot_price: LotPrice | None = None, send_chat: SendChat | None = None,
                 download_image: DownloadImage | None = None,
                 send_qr_to_admin: SendQRToAdmin | None = None,
                 qr_approver: WaydroidQRApprover | None = None):
        self.db = db
        self.rental_seconds = rental_seconds
        self.notify_admin = notify_admin or self._noop
        self.api = api or RiotAccessAPI()
        self.lot_toggle = lot_toggle
        self.deliver = deliver
        self.lot_price = lot_price
        self.send_chat = send_chat
        self.download_image = download_image
        self.send_qr_to_admin = send_qr_to_admin
        self.qr_approver = qr_approver
        self._qr_lock = asyncio.Lock()
        self._tasks: dict[int, asyncio.Task] = {}



    async def _noop(self, text: str) -> None:
        return None

    def provision(self, count: int = 10) -> None:
        for account_id in range(1, count + 1):
            self.db.execute("INSERT OR IGNORE INTO valorant_accounts(account_id,lot_id) VALUES(?,?)",
                            (account_id, f"valorant-{account_id}"))
            self.db.execute("INSERT OR IGNORE INTO lots(lot_id,title,active) VALUES(?,?,1)",
                            (f"valorant-{account_id}", f"Valorant аренда #{account_id}"))

    def set_price(self, account_id: int, price: float) -> None:
        if price < 0:
            raise ValueError("Цена не может быть отрицательной.")
        row = self.db.one("SELECT lot_id FROM valorant_accounts WHERE account_id=?", (account_id,))
        if not row:
            raise ValueError("Аккаунт не найден.")
        self.db.execute("UPDATE valorant_accounts SET price=? WHERE account_id=?", (price, account_id))
        self.db.execute("UPDATE lots SET price=? WHERE lot_id=?", (price, row["lot_id"]))

    async def apply_auto_dump_price(self, account_id: int, proposed_price: float) -> float:
        """Применяет цену автодампа, но никогда не опускает её ниже настройки floor."""
        floor = float(self.db.get_setting("auto_dump_min_price", "1.00"))
        price = max(floor, float(proposed_price))
        row = self.db.one("SELECT l.external_lot_id FROM valorant_accounts a JOIN lots l USING(lot_id) "
                          "WHERE a.account_id=?", (account_id,))
        if not row:
            raise ValueError("Аккаунт не найден.")
        if self.lot_price and row["external_lot_id"]:
            await self.lot_price(str(row["external_lot_id"]), price)
        self.set_price(account_id, price)
        return price

    def set_active(self, account_id: int, active: bool) -> None:
        row = self.db.one("SELECT lot_id,status FROM valorant_accounts WHERE account_id=?", (account_id,))
        if not row:
            raise ValueError("Аккаунт не найден.")
        if active and row["status"] != "available":
            raise ValueError("Лот нельзя активировать, пока доступ не отозван и аренда не завершена.")
        self.db.execute("UPDATE lots SET active=? WHERE lot_id=?", (int(active), row["lot_id"]))

    async def on_order_paid(self, order: dict[str, Any]) -> None:
        platform_lot_id = str(order.get("lot_id", ""))
        description = str(order.get("description", "")).casefold()
        account = None
        if platform_lot_id:
            account = self.db.one("SELECT * FROM valorant_accounts a JOIN lots l USING(lot_id) "
                                  "WHERE l.external_lot_id=? OR a.lot_id=?", (platform_lot_id, platform_lot_id))
        if not account and description:
            for candidate in self.db.all("SELECT a.*,l.title,l.order_match,l.external_lot_id FROM valorant_accounts a JOIN lots l USING(lot_id)"):
                marker = (candidate["order_match"] or candidate["title"]).casefold()
                if marker and marker in description:
                    account = candidate
                    break
        if not account:
            return
        lot_id = account["lot_id"]
        order_id = str(order.get("order_id", ""))
        if order_id and self.db.one("SELECT 1 FROM processed_orders WHERE order_id=?", (order_id,)):
            return
        now = int(order.get("paid_at") or time.time())
        until = now + self.rental_seconds
        # Условное обновление не допускает двойную выдачу при повторном событии.
        cur = self.db.execute("UPDATE valorant_accounts SET status='reserved',order_id=?,buyer=?,rented_until=?,last_error=NULL "
                              "WHERE account_id=? AND status='available'",
                              (order_id, str(order.get("buyer", "")), until, account["account_id"]))
        if cur.rowcount != 1:
            return
        self.db.execute("INSERT OR IGNORE INTO processed_orders(order_id) VALUES(?)", (order_id,))
        self.db.execute("UPDATE lots SET active=0 WHERE lot_id=?", (lot_id,))
        if self.lot_toggle and account["external_lot_id"]:
            try:
                await self.lot_toggle(str(account["external_lot_id"]), False)
            except Exception as exc:
                self.db.log("ERROR", "funpay_lot_deactivate", str(exc))
                await self.notify_admin(f"Заказ {order_id} зарезервирован, но FunPay не подтвердил деактивацию лота {account['external_lot_id']}: {exc}")
        self.db.log("INFO", "valorant_reserved", f"account={account['account_id']} order={order_id}")
        delivery = self.db.one("SELECT delivery_text FROM lots WHERE lot_id=?", (lot_id,))
        if self.deliver and delivery and delivery["delivery_text"]:
            try:
                await self.deliver(str(order.get("buyer", "")), delivery["delivery_text"])
            except Exception as exc:
                self.db.log("ERROR", "order_delivery_failed", f"order={order_id}: {exc}")
                await self.notify_admin(f"Заказ {order_id} зарезервирован, но сообщение покупателю не отправлено: {exc}")
        self._schedule(account["account_id"], until)

    async def on_message(self, message: dict[str, Any]) -> None:
        chat_id = str(message.get("chat_id", ""))
        image_url = str(message.get("image_url", "") or "")
        text = str(message.get("text", "")).strip().lower()
        pending = self.db.one("SELECT * FROM qr_requests WHERE chat_id=? AND status='waiting'", (chat_id,))
        if pending:
            if int(time.time()) - int(pending["created_at"]) > 90:
                self.db.execute("UPDATE qr_requests SET status='expired',updated_at=? WHERE chat_id=?", (int(time.time()), chat_id))
                if text == "!qr":
                    pending = None
                else:
                    await self._send_chat(chat_id, "Время ожидания QR истекло. Отправьте !qr и затем новый скриншот.")
                    return
            elif image_url:
                await self._handle_qr_image(chat_id, pending, image_url)
                return
            elif text and text != "!qr":
                await self._send_chat(chat_id, "Пришлите ТОЛЬКО QR код авторизации в Riot Client")
                return
        if text != "!qr":
            return
        buyer = str(message.get("buyer", ""))
        row = self.db.one("SELECT * FROM valorant_accounts WHERE buyer=? AND status='reserved' ORDER BY rented_until LIMIT 1", (buyer,))
        if not row:
            await self._send_chat(chat_id, "Для этого чата не найдена активная аренда Valorant. Обратитесь к продавцу.")
            return
        if not chat_id:
            return
        now = int(time.time())
        self.db.execute("UPDATE valorant_accounts SET qr_requested_at=? WHERE account_id=?", (now, row["account_id"]))
        self.db.execute("INSERT INTO qr_requests(chat_id,buyer,account_id,status,created_at,updated_at) VALUES(?,?,?,'waiting',?,?) "
                        "ON CONFLICT(chat_id) DO UPDATE SET buyer=excluded.buyer,account_id=excluded.account_id," 
                        "status='waiting',created_at=excluded.created_at,updated_at=excluded.updated_at",
                        (chat_id, buyer, row["account_id"], now, now))
        await self._send_chat(chat_id, "Пришлите ТОЛЬКО QR код авторизации в Riot Client")

    async def _send_chat(self, chat_id: str, text: str) -> None:
        if self.send_chat and chat_id:
            await self.send_chat(chat_id, text)

    async def _handle_qr_image(self, chat_id: str, pending: Any, image_url: str) -> None:
        if not self.download_image:
            await self._send_chat(chat_id, "Приём QR временно недоступен. Попробуйте позже.")
            return
        async with self._qr_lock:
            current = self.db.one("SELECT status FROM qr_requests WHERE chat_id=?", (chat_id,))
            if not current or current["status"] != "waiting":
                return
            try:
                from bot.qr_image import extract_qr_crop
                raw = await self.download_image(image_url)
                cropped = extract_qr_crop(raw)
                if cropped is None:
                    await self._send_chat(chat_id, "QR-код на изображении не найден. Пришлите скриншот с QR-кодом Riot Client.")
                    return

                account_id = int(pending["account_id"])
                now = int(time.time())

                if self.qr_approver:
                    screen = await self.qr_approver.approve(cropped, account_id=account_id)
                    self.db.execute("UPDATE qr_requests SET status='approved',updated_at=? WHERE chat_id=?", (now, chat_id))
                    await self._send_chat(chat_id, "Вход по QR подтверждён! Проверяйте клиент.")
                    if self.send_qr_to_admin:
                        await self.send_qr_to_admin(account_id, str(pending["buyer"]), chat_url(chat_id), screen or cropped)
                else:
                    if not self.send_qr_to_admin:
                        raise RuntimeError("Не настроена доставка QR администратору")
                    await self.send_qr_to_admin(account_id, str(pending["buyer"]), chat_url(chat_id), cropped)
                    self.db.execute("UPDATE qr_requests SET status='received',updated_at=? WHERE chat_id=?", (now, chat_id))
                    await self._send_chat(chat_id, "Скриншот получен. Администратор проверит запрос.")
            except Exception as exc:
                self.db.log("ERROR", "valorant_qr_receive_failed", f"chat={chat_id}: {exc}")
                await self.notify_admin(f"Не удалось обработать QR из чата {chat_url(chat_id)}: {exc}")
                await self._send_chat(chat_id, "Не удалось обработать изображение. Попробуйте прислать скриншот ещё раз.")



    def restore_timers(self) -> None:
        now = int(time.time())
        for row in self.db.all("SELECT account_id,rented_until FROM valorant_accounts WHERE status='reserved' AND rented_until IS NOT NULL"):
            self._schedule(row["account_id"], max(now, int(row["rented_until"])))

    def _schedule(self, account_id: int, until: int) -> None:
        old = self._tasks.pop(account_id, None)
        if old:
            old.cancel()
        self._tasks[account_id] = asyncio.create_task(self._timer(account_id, until))

    async def _timer(self, account_id: int, until: int) -> None:
        try:
            for remaining in self.NOTICES:
                wait = until - remaining - int(time.time())
                if wait > 0:
                    await asyncio.sleep(wait)
                current = self.db.one("SELECT status FROM valorant_accounts WHERE account_id=?", (account_id,))
                if not current or current["status"] != "reserved":
                    return
                minutes = remaining // 60
                await self.notify_admin(f"Аренда Valorant #{account_id} завершится через {minutes} минут.")
            wait = until - int(time.time())
            if wait > 0:
                await asyncio.sleep(wait)
            await self._expire(account_id)
        except asyncio.CancelledError:
            raise
        finally:
            self._tasks.pop(account_id, None)

    async def _expire(self, account_id: int) -> None:
        row = self.db.one("SELECT * FROM valorant_accounts WHERE account_id=? AND status='reserved'", (account_id,))
        if not row:
            return
        self.db.execute("UPDATE valorant_accounts SET status='revoking' WHERE account_id=?", (account_id,))
        try:
            confirmed = await self.api.revoke_sessions(account_id)
            if confirmed is not True:
                raise RuntimeError("Провайдер не подтвердил отзыв доступа.")
            self.db.execute("UPDATE valorant_accounts SET status='available',order_id=NULL,buyer=NULL,rented_until=NULL WHERE account_id=?", (account_id,))
            if self.lot_toggle and row["external_lot_id"]:
                await self.lot_toggle(str(row["external_lot_id"]), True)
            self.db.execute("UPDATE lots SET active=1 WHERE lot_id=?", (row["lot_id"],))
            self.db.log("INFO", "valorant_access_revoked", f"account={account_id}")
        except Exception as exc:
            self.db.execute("UPDATE valorant_accounts SET status='error',last_error=? WHERE account_id=?", (str(exc)[:500], account_id))
            await self.notify_admin(f"Ошибка отзыва доступа для Valorant #{account_id}. Лот оставлен выключенным: {exc}")

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
