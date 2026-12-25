import asyncio
import logging
import time

from aiogram import Bot, Dispatcher
from aiogram.types import BufferedInputFile
from aiogram.fsm.storage.memory import MemoryStorage

from bot.config import Settings
from bot.db import Database
from bot.funpay import FunPayAdapter, chat_url
from bot.plugins.manager import PluginManager
from bot.plugins.automation import AutomationPlugin
from bot.plugins.valorant import ValorantPlugin
from bot.price_dump import PriceDumpService
from bot.telegram import build_router
from bot.waydroid_qr import WaydroidQRApprover


async def run() -> None:
    settings = Settings.from_env()
    settings.validate_for_start()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    db = Database(settings.database_path)
    _seed_app_settings(db, settings)
    adapter = FunPayAdapter(settings.funpay_golden_key, settings.funpay_poll_seconds,
                            settings.test_mode, settings.funpay_user_agent)
    qr_approver = None
    if settings.waydroid_enabled:
        qr_approver = WaydroidQRApprover(
            waydroid_ip=settings.waydroid_ip,
            video_device=settings.waydroid_video_device,
            tap_profile=(settings.waydroid_tap_profile_x, settings.waydroid_tap_profile_y),
            tap_scan=(settings.waydroid_tap_scan_x, settings.waydroid_tap_scan_y),
            tap_confirm=(settings.waydroid_tap_confirm_x, settings.waydroid_tap_confirm_y),
            scan_wait_seconds=settings.waydroid_scan_wait_seconds,
        )
    valorant = ValorantPlugin(db, settings.valorant_rental_hours * 3600,
                              lot_toggle=adapter.set_lot_active, deliver=adapter.send_order_message,
                              lot_price=adapter.set_lot_price, send_chat=adapter.send_message,
                              download_image=adapter.download_chat_image,
                              qr_approver=qr_approver)
    valorant.provision(settings.valorant_account_count)
    manager = PluginManager()
    manager.register(valorant)
    bot = Bot(settings.telegram_token) if settings.telegram_token else None

    async def notify_admin(text: str) -> None:
        if bot:
            await bot.send_message(settings.admin_id, text)

    async def send_qr_to_admin(account_id: int, buyer: str, link: str, image: bytes) -> None:
        if not bot:
            raise RuntimeError("Telegram-бот не настроен")
        await bot.send_photo(
            settings.admin_id,
            photo=BufferedInputFile(image, filename=f"riot_qr_account_{account_id}.png"),
            caption=f"QR получен от {buyer} для аренды Valorant #{account_id}.\nДиалог FunPay: {link}",
        )

    valorant.notify_admin = notify_admin
    valorant.send_qr_to_admin = send_qr_to_admin
    async def send_funpay_message(chat_id: str, text: str) -> None:
        await adapter.send_message(chat_id, text)
    async def notify_help(buyer: str, chat_id: str, _text: str) -> None:
        link = chat_url(chat_id)
        await notify_admin(f"Покупателю {buyer} нужна помощь в чате FunPay.\nОткройте диалог: {link}")
        db.log("INFO", "help_requested", f"buyer={buyer} chat_id={chat_id}")
    manager.register(AutomationPlugin(db, send_funpay_message, settings.auto_reply_text, notify_help))
    price_dump = PriceDumpService(db, adapter.market_snapshot, adapter.set_lot_price)
    valorant.restore_timers()
    try:
        if bot:
            dp = Dispatcher(storage=MemoryStorage())
            dp.include_router(build_router(settings.admin_id, db, valorant, adapter, settings.test_mode))
            await adapter.start()
            consumer = asyncio.create_task(_consume(adapter, manager, db, valorant))
            bump_task = asyncio.create_task(_auto_bump(adapter, db))
            dump_task = asyncio.create_task(_auto_dump(price_dump, db))
            try:
                await dp.start_polling(bot)
            finally:
                consumer.cancel()
                bump_task.cancel()
                dump_task.cancel()
                await asyncio.gather(consumer, bump_task, dump_task, return_exceptions=True)
        else:
            logging.warning("TELEGRAM_BOT_TOKEN не задан; панель не запущена. Тестовый режим оставлен без внешних подключений.")
            await asyncio.Event().wait()
    finally:
        await adapter.close()
        await valorant.close()
        if bot:
            await bot.session.close()
        db.close()


async def _consume(adapter: FunPayAdapter, manager: PluginManager, db: Database,
                   valorant: ValorantPlugin) -> None:
    while True:
        kind, payload = await adapter.next_event()
        try:
            if kind == "order":
                valorant.rental_seconds = max(1, int(db.get_setting("valorant_rental_hours", "4"))) * 3600
                await manager.dispatch_order(payload)
            elif kind == "message": await manager.dispatch_message(payload)
            if kind == "order":
                order_id = str(payload.get("order_id", ""))
                if order_id:
                    db.execute("INSERT OR IGNORE INTO sales(order_id,lot_id,buyer,description,price) VALUES(?,?,?,?,?)",
                               (order_id, str(payload.get("lot_id", "")), str(payload.get("buyer", "")),
                                str(payload.get("description", "")), float(payload.get("price", 0) or 0)))
            db.execute("INSERT INTO stats(key,value) VALUES(?,1) ON CONFLICT(key) DO UPDATE SET value=value+1", (kind,))
            if kind == "message":
                details = f"chat_id={payload.get('chat_id', '')} buyer={payload.get('buyer', '')}"
            else:
                details = str(payload)
            db.log("INFO", f"funpay_{kind}", details)
        except Exception as exc:
            db.log("ERROR", f"funpay_{kind}", str(exc))
            logging.exception("Ошибка обработки события FunPay")


def _seed_app_settings(db: Database, settings: Settings) -> None:
    defaults = {
        "auto_bump_enabled": "1" if settings.auto_bump_enabled else "0",
        "auto_bump_interval_seconds": str(settings.auto_bump_interval_seconds),
        "auto_reply_text": settings.auto_reply_text,
        "auto_reply_empty": "0",
        "valorant_rental_hours": str(settings.valorant_rental_hours),
        "auto_dump_min_price": "1.00",
        "auto_dump_enabled": "1",
        "auto_dump_interval_seconds": "900",
        "auto_dump_undercut": "1.00",
        "auto_dump_raise_threshold_percent": "10",
        "auto_dump_last_run": str(int(time.time())),
        "auto_bump_last_run": str(int(time.time())),
    }
    for key, value in defaults.items():
        db.execute("INSERT OR IGNORE INTO app_settings(key,value) VALUES(?,?)", (key, value))


async def _auto_bump(adapter: FunPayAdapter, db: Database) -> None:
    while True:
        await asyncio.sleep(10)
        if db.get_setting("auto_bump_enabled", "1") != "1":
            continue
        interval = max(60, int(db.get_setting("auto_bump_interval_seconds", "21600")))
        now = int(time.time())
        last = int(db.get_setting("auto_bump_last_run", str(now)))
        if now - last < interval:
            continue
        rows = db.all("SELECT DISTINCT category_id,subcategory_id FROM lots WHERE active=1 "
                      "AND category_id IS NOT NULL AND subcategory_id IS NOT NULL")
        grouped: dict[int, list[int]] = {}
        for row in rows:
            grouped.setdefault(int(row["category_id"]), []).append(int(row["subcategory_id"]))
        for category_id, subcategories in grouped.items():
            try:
                await adapter.raise_lots(category_id, sorted(set(subcategories)))
                db.execute("INSERT INTO stats(key,value) VALUES('lot_raises',1) ON CONFLICT(key) DO UPDATE SET value=value+1")
                db.log("INFO", "auto_bump", f"category={category_id} subcategories={sorted(set(subcategories))}")
            except Exception as exc:
                db.log("ERROR", "auto_bump_failed", f"category={category_id}: {exc}")
                logging.exception("Автоподнятие лотов не удалось")
        db.set_setting("auto_bump_last_run", str(now))


async def _auto_dump(service: PriceDumpService, db: Database) -> None:
    while True:
        await asyncio.sleep(10)
        if db.get_setting("auto_dump_enabled", "1") != "1":
            continue
        interval = max(60, int(db.get_setting("auto_dump_interval_seconds", "900")))
        now = int(time.time())
        last = int(db.get_setting("auto_dump_last_run", str(now)))
        if now - last < interval:
            continue
        try:
            changes = await service.run_once()
            if changes:
                db.execute("INSERT INTO stats(key,value) VALUES('auto_dump_changes',?) "
                           "ON CONFLICT(key) DO UPDATE SET value=value+excluded.value", (len(changes),))
                logging.info("Автодамп обновил цены: %s", "; ".join(changes))
        except Exception as exc:
            db.log("ERROR", "auto_dump_failed", str(exc))
            logging.exception("Автодамп не смог обновить цены")
        finally:
            db.set_setting("auto_dump_last_run", str(now))


if __name__ == "__main__":
    asyncio.run(run())
