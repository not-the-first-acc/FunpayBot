"""Граница для синхронной FunPayAPI и асинхронного приложения."""
import asyncio
import logging
import threading
import time
import requests
from typing import Any
from urllib.parse import urlparse, parse_qs, quote, urljoin

log = logging.getLogger(__name__)


def chat_url(chat_id: str) -> str:
    return f"https://funpay.com/chat/?node={quote(str(chat_id), safe='-')}"


def normalize_event(event: Any) -> tuple[str, dict[str, Any]] | None:
    """Преобразует FunPayAPI event без утечки классов библиотеки в бизнес-слой."""
    kind = str(getattr(getattr(event, "type", None), "name", getattr(event, "type", ""))).upper()
    if "NEW_ORDER" in kind:
        order = getattr(event, "order", None)
        if order is None:
            return None
        status_obj = getattr(order, "status", "")
        status = str(getattr(status_obj, "name", status_obj)).lower()
        # FunPayAPI обычно создаёт NewOrderEvent для нового оплаченного заказа;
        # если статус присутствует, принимаем только однозначно оплаченные варианты.
        if status and not any(s in status for s in ("paid", "оплачен", "closed", "закрыт")):
            return None
        return "order", {
            "order_id": str(getattr(order, "id", "")),
            "lot_id": str(getattr(order, "lot_id", getattr(order, "offer_id", "")) or ""),
            "description": str(getattr(order, "description", "")),
            "subcategory_name": str(getattr(order, "subcategory_name", "")),
            "buyer": str(getattr(order, "buyer_username", getattr(order, "buyer", ""))),
            "price": float(getattr(order, "price", 0) or 0),
            "paid_at": None,
        }
    if "NEW_MESSAGE" in kind:
        message = getattr(event, "message", None)
        if message is None:
            return None
        return "message", {
            "chat_id": str(getattr(message, "chat_id", "")),
            "buyer": str(getattr(message, "author", "")),
            "author_id": getattr(message, "author_id", None),
            "text": str(getattr(message, "text", "")),
            "image_url": str(getattr(message, "image_link", "") or ""),
        }
    return None


class FunPayAdapter:
    def __init__(self, golden_key: str, poll_seconds: int, test_mode: bool,
                 user_agent: str = ""):
        self.golden_key, self.poll_seconds, self.test_mode = golden_key, poll_seconds, test_mode
        self.user_agent = user_agent.strip()
        self.queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.account: Any = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._operation_lock = asyncio.Lock()
        self._ready = threading.Event()
        self._startup_error: Exception | None = None

    async def start(self) -> None:
        if self.test_mode:
            log.info("Тестовый режим: подключение FunPay выключено")
            return
        self.loop = asyncio.get_running_loop()
        self._ready.clear()
        self._startup_error = None
        self.thread = threading.Thread(target=self._listen, daemon=True, name="funpay-runner")
        self.thread.start()
        deadline = time.monotonic() + 30
        while not self._ready.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        if not self._ready.is_set():
            raise TimeoutError("FunPay не завершил авторизацию за 30 секунд")
        if self._startup_error:
            raise RuntimeError(f"Не удалось подключить FunPay: {self._startup_error}") from self._startup_error

    def _listen(self) -> None:
        try:
            from FunPayAPI import Account, Runner
            self.account = Account(self.golden_key, user_agent=self.user_agent or None).get()
            runner = Runner(self.account)
            self._ready.set()
            for event in runner.listen(requests_delay=self.poll_seconds, ignore_exceptions=True):
                if self.stop.is_set():
                    break
                normalized = normalize_event(event)
                if normalized:
                    kind, payload = normalized
                    if kind == "message" and payload.get("author_id") == getattr(self.account, "id", None):
                        continue
                    if self.loop is not None:
                        asyncio.run_coroutine_threadsafe(self.queue.put((kind, payload)), self.loop)
        except Exception as exc:
            self._startup_error = exc
            self._ready.set()
            log.exception("FunPay listener stopped")

    async def next_event(self) -> tuple[str, dict[str, Any]]:
        return await self.queue.get()

    async def close(self) -> None:
        self.stop.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=5)

    async def set_lot_active(self, lot_id: str, active: bool) -> None:
        if self.test_mode:
            log.info("[TEST] lot %s active=%s", lot_id, active)
            return
        async with self._operation_lock:
            self._edit_lot(int(lot_id), "active", bool(active))

    async def set_lot_price(self, lot_id: str, price: float) -> None:
        if self.test_mode:
            log.info("[TEST] lot %s price=%s", lot_id, price)
            return
        async with self._operation_lock:
            self._edit_lot(int(lot_id), "price", float(price))

    async def get_lot(self, lot_id: int) -> Any:
        if self.test_mode:
            return type("LotFields", (), {"title_ru": f"Тестовый лот {lot_id}"})()
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        async with self._operation_lock:
            return self._get_lot(lot_id)

    async def inspect_lot_url(self, url: str) -> dict[str, Any]:
        parsed = urlparse(url.strip())
        if parsed.scheme != "https" or parsed.netloc.lower() not in {"funpay.com", "www.funpay.com"}:
            raise ValueError("Нужна ссылка https://funpay.com/lots/offerEdit?...")
        if parsed.path.rstrip("/") != "/lots/offerEdit":
            raise ValueError("Это не ссылка редактирования лота FunPay")
        query = parse_qs(parsed.query)
        try:
            node_id = int(query["node"][0])
            lot_id = int(query["offer"][0])
        except (KeyError, IndexError, ValueError) as exc:
            raise ValueError("В ссылке должны быть параметры node и offer") from exc
        if self.test_mode:
            return {"lot_id": lot_id, "node_id": node_id, "category_id": node_id,
                    "title": f"Тестовый лот {lot_id}", "price": 0.0}
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        async with self._operation_lock:
            fields = self._get_lot(lot_id)
            subcategory = self.account.get_subcategory(self._common_subcategory_type(), node_id)
        if subcategory is None:
            raise ValueError(f"FunPay node={node_id} не найден среди обычных подкатегорий")
        return {"lot_id": lot_id, "node_id": node_id, "category_id": int(subcategory.category.id),
                "title": str(fields.title_ru or fields.title_en or f"Лот {lot_id}"),
                "price": float(fields.price or 0)}

    @staticmethod
    def _common_subcategory_type() -> Any:
        from FunPayAPI import enums
        return enums.SubCategoryTypes.COMMON

    def _get_lot(self, lot_id: int) -> Any:
        return self.account.get_lot_fields(lot_id)

    def _edit_lot(self, lot_id: int, field: str, value: Any) -> None:
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        fields = self.account.get_lot_fields(lot_id)
        setattr(fields, field, value)
        fields.renew_fields()
        self.account.save_lot(fields)

    async def raise_lots(self, category_id: int, subcategory_ids: list[int]) -> bool:
        if self.test_mode:
            log.info("[TEST] raise category=%s subcategories=%s", category_id, subcategory_ids)
            return True
        async with self._operation_lock:
            return self._raise_lots(category_id, subcategory_ids)

    async def market_snapshot(self, subcategory_id: int) -> tuple[list[dict[str, Any]], set[str]]:
        if self.test_mode:
            log.info("[TEST] read marketplace node=%s", subcategory_id)
            return [], set()
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        async with self._operation_lock:
            return self._market_snapshot(int(subcategory_id))

    def _market_snapshot(self, subcategory_id: int) -> tuple[list[dict[str, Any]], set[str]]:
        from FunPayAPI import enums
        public_lots = self.account.get_subcategory_public_lots(enums.SubCategoryTypes.COMMON, subcategory_id)
        own_profile = self.account.get_user(self.account.id)
        own_lot_ids = {str(lot.id) for lot in own_profile.get_lots()}
        ordered = [{"lot_id": str(lot.id), "price": float(lot.price)} for lot in public_lots]
        return ordered, own_lot_ids

    def _raise_lots(self, category_id: int, subcategory_ids: list[int]) -> bool:
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        return bool(self.account.raise_lots(category_id, subcategories=subcategory_ids))

    async def send_message(self, chat_id: str, text: str) -> None:
        if self.test_mode:
            log.info("[TEST] message chat=%s: %s", chat_id, text)
            return
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        async with self._operation_lock:
            self._send_message(chat_id, text)

    async def download_chat_image(self, image_url: str, max_bytes: int = 15 * 1024 * 1024) -> bytes:
        """Скачивает вложение FunPay с проверенного домена с ограничением размера."""
        if self.test_mode:
            raise RuntimeError("В тестовом режиме изображения FunPay недоступны")
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        url = urljoin("https://funpay.com/", str(image_url).strip())
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        allowed_hosts = {"funpay.com", "sfunpay.com"}
        is_funpay_subdomain = host.endswith(".funpay.com") or host.endswith(".sfunpay.com")
        if parsed.scheme != "https" or (host not in allowed_hosts and not is_funpay_subdomain):
            raise ValueError("Вложение должно находиться на домене FunPay")
        async with self._operation_lock:
            response = await asyncio.to_thread(
                requests.get,
                url,
                headers={"accept": "image/*", "user-agent": self.account.user_agent or "Mozilla/5.0"},
                timeout=20,
            )
            response.raise_for_status()
        content_type = str(getattr(response, "headers", {}).get("Content-Type", "")).split(";", 1)[0].lower()
        content = bytes(getattr(response, "content", b""))
        if not content_type.startswith("image/"):
            raise ValueError("Вложение FunPay не является изображением")
        if not content or len(content) > max_bytes:
            raise ValueError("Размер изображения пустой или превышает 15 МБ")
        return content

    def _send_message(self, chat_id: str, text: str) -> None:
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        self.account.send_message(chat_id, text)

    async def send_order_message(self, buyer: str, text: str) -> None:
        if self.test_mode:
            log.info("[TEST] order message buyer=%s: %s", buyer, text)
            return
        async with self._operation_lock:
            self._send_order_message(buyer, text)

    def _send_order_message(self, buyer: str, text: str) -> None:
        if self.account is None:
            raise RuntimeError("FunPay аккаунт не подключён")
        chat = self.account.get_chat_by_name(buyer, True)
        self.account.send_message(chat.id, text)
