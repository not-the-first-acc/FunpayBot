import asyncio
import logging

from aiogram import Router, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup,
                           InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton,
                           BufferedInputFile)

from bot.db import Database
from bot.plugins.valorant import ValorantPlugin
from bot.funpay import FunPayAdapter
from bot.qr_image import extract_qr_crop

log = logging.getLogger(__name__)


class SettingsInput(StatesGroup):
    waiting_value = State()


def build_router(admin_id: int, db: Database, valorant: ValorantPlugin,
                 adapter: FunPayAdapter, test_mode: bool) -> Router:
    router = Router(name="admin")
    qr_lock = asyncio.Lock()

    def admin(message: Message) -> bool:
        return bool(message.from_user and message.from_user.id == admin_id)

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if not admin(message):
            return
        keyboard = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="⚙️ Настройки"), KeyboardButton(text="📊 Статус")],
            [KeyboardButton(text="🛍 Лоты")],
        ], resize_keyboard=True)
        await message.answer("Панель FunPay запущена. Настройки меняются здесь, без перезапуска.", reply_markup=keyboard)

    @router.message(Command("settings"))
    @router.message(F.text == "⚙️ Настройки")
    async def show_settings(message: Message, state: FSMContext) -> None:
        if not admin(message): return
        await state.clear()
        await message.answer(_settings_text(db), reply_markup=_settings_keyboard(db))

    @router.callback_query(F.data.startswith("settings:"))
    async def settings_action(callback: CallbackQuery, state: FSMContext) -> None:
        if not callback.from_user or callback.from_user.id != admin_id:
            await callback.answer("Нет доступа", show_alert=True)
            return
        action = callback.data.removeprefix("settings:")
        if action == "toggle_bump":
            enabled = db.get_setting("auto_bump_enabled", "1") != "1"
            db.set_setting("auto_bump_enabled", "1" if enabled else "0")
        elif action == "toggle_empty":
            enabled = db.get_setting("auto_reply_empty", "0") != "1"
            db.set_setting("auto_reply_empty", "1" if enabled else "0")
        elif action == "toggle_dump":
            enabled = db.get_setting("auto_dump_enabled", "1") != "1"
            db.set_setting("auto_dump_enabled", "1" if enabled else "0")
        elif action in {"bump_interval", "rental_hours", "reply_text", "dump_min",
                        "dump_interval", "dump_undercut", "dump_threshold"}:
            labels = {
                "bump_interval": "Введите интервал автоподнятия в часах (от 1 до 168):",
                "rental_hours": "Введите длительность аренды в часах (от 1 до 24):",
                "reply_text": "Введите текст автоответа. Отправьте «-», чтобы очистить и выключить автоответ:",
                "dump_min": "Введите минимальную цену автодампа в рублях (например 1):",
                "dump_interval": "Введите интервал автодампа в минутах (от 1 до 1440):",
                "dump_undercut": "На сколько рублей ставить цену ниже конкурента? (например 1):",
                "dump_threshold": "На сколько процентов должна отличаться цена следующего продавца, чтобы поднять вашу? (1–100):",
            }
            await state.update_data(setting=action)
            await state.set_state(SettingsInput.waiting_value)
            await callback.message.answer(labels[action])
            await callback.answer()
            return
        elif action == "close":
            await state.clear()
            await callback.answer()
            return
        if callback.message:
            await callback.message.edit_text(_settings_text(db), reply_markup=_settings_keyboard(db))
        await callback.answer("Настройки обновлены")

    @router.message(SettingsInput.waiting_value, F.text)
    async def save_setting(message: Message, state: FSMContext) -> None:
        if not admin(message): return
        data = await state.get_data()
        key = data.get("setting")
        raw = (message.text or "").strip()
        if raw.lower() == "/cancel":
            await state.clear()
            await message.answer("Изменение отменено.", reply_markup=_settings_keyboard(db))
            return
        try:
            if key == "bump_interval":
                hours = int(raw)
                if not 1 <= hours <= 168: raise ValueError
                db.set_setting("auto_bump_interval_seconds", str(hours * 3600))
            elif key == "rental_hours":
                hours = int(raw)
                if not 1 <= hours <= 24: raise ValueError
                db.set_setting("valorant_rental_hours", str(hours))
            elif key == "reply_text":
                text = "" if raw == "-" else raw
                if len(text) > 3500: raise ValueError
                db.set_setting("auto_reply_text", text)
            elif key == "dump_min":
                price = float(raw.replace(",", "."))
                if not 0.01 <= price <= 1_000_000: raise ValueError
                db.set_setting("auto_dump_min_price", f"{price:.2f}")
            elif key == "dump_interval":
                minutes = int(raw)
                if not 1 <= minutes <= 1440: raise ValueError
                db.set_setting("auto_dump_interval_seconds", str(minutes * 60))
            elif key == "dump_undercut":
                amount = float(raw.replace(",", "."))
                if not 0.01 <= amount <= 100_000: raise ValueError
                db.set_setting("auto_dump_undercut", f"{amount:.2f}")
            elif key == "dump_threshold":
                percent = float(raw.replace(",", "."))
                if not 1 <= percent <= 100: raise ValueError
                db.set_setting("auto_dump_raise_threshold_percent", f"{percent:g}")
            else:
                raise ValueError
        except ValueError:
            await message.answer("Значение не подходит. Проверьте диапазон и попробуйте ещё раз.")
            return
        await state.clear()
        await message.answer("Сохранено. Настройка применяется без перезапуска.", reply_markup=_settings_keyboard(db))

    @router.message(Command("cancel"), SettingsInput.waiting_value)
    async def cancel_setting(message: Message, state: FSMContext) -> None:
        if not admin(message): return
        await state.clear()
        await message.answer("Изменение отменено.", reply_markup=_settings_keyboard(db))

    @router.message(F.text == "📊 Статус")
    async def status_button(message: Message) -> None:
        if not admin(message): return
        await status(message)

    @router.message(F.text == "🛍 Лоты")
    async def lots_button(message: Message) -> None:
        if not admin(message): return
        await lots(message)

    @router.message(Command("status"))
    async def status(message: Message) -> None:
        if not admin(message): return
        accounts = db.all("SELECT status,COUNT(*) n FROM valorant_accounts GROUP BY status")
        stats = db.all("SELECT key,value FROM stats ORDER BY key")
        stats_text = ", ".join(f"{r['key']}={r['value']}" for r in stats) or "событий пока нет"
        sales = db.one("SELECT COUNT(*) AS n,COALESCE(SUM(price),0) AS total FROM sales")
        await message.answer(f"Режим: {'ТЕСТОВЫЙ' if test_mode else 'БОЕВОЙ'}\nValorant: " + ", ".join(f"{r['status']}={r['n']}" for r in accounts) + f"\nПродажи: {sales['n']}, сумма {sales['total']:.2f}\nСобытия: {stats_text}")

    @router.message(Command("lots"))
    async def lots(message: Message) -> None:
        if not admin(message): return
        rows = db.all("SELECT a.account_id,a.lot_id,a.price,a.status,l.active,l.external_lot_id,l.category_id,l.subcategory_id "
                      "FROM valorant_accounts a JOIN lots l USING(lot_id) ORDER BY account_id")
        if not test_mode:
            for row in rows:
                if not row["external_lot_id"]:
                    continue
                try:
                    fields = await adapter.get_lot(int(row["external_lot_id"]))
                    if fields is None:
                        continue
                    live_price = float(fields.price)
                    live_active = bool(fields.active)
                    db.execute("UPDATE valorant_accounts SET price=? WHERE account_id=?",
                               (live_price, row["account_id"]))
                    db.execute("UPDATE lots SET price=?,active=? WHERE lot_id=?",
                               (live_price, int(live_active), row["lot_id"]))
                except Exception as exc:
                    log.warning("Could not refresh FunPay lot %s: %s", row["external_lot_id"], exc)
            rows = db.all("SELECT a.account_id,a.lot_id,a.price,a.status,l.active,l.external_lot_id,l.category_id,l.subcategory_id "
                          "FROM valorant_accounts a JOIN lots l USING(lot_id) ORDER BY account_id")
        await message.answer("\n".join(f"#{r['account_id']}: {r['price']:.2f}, {r['status']}, "
                                      f"{'вкл' if r['active'] else 'выкл'}, FunPay={r['external_lot_id'] or 'не привязан'}"
                                      for r in rows) or "Лоты не настроены")

    @router.message(Command("price"))
    async def price(message: Message) -> None:
        if not admin(message): return
        try:
            _, idx, raw = (message.text or "").split(maxsplit=2)
            account_id, amount = int(idx), float(raw.replace(",", "."))
            row = db.one("SELECT l.external_lot_id FROM valorant_accounts a JOIN lots l USING(lot_id) WHERE a.account_id=?", (account_id,))
            if not row:
                raise ValueError("Аккаунт не найден")
            if not test_mode and not row["external_lot_id"]:
                raise ValueError("Сначала привяжите FunPay-лот командой /bind")
            if row["external_lot_id"]:
                await adapter.set_lot_price(str(row["external_lot_id"]), amount)
            valorant.set_price(account_id, amount)
            await message.answer(f"Цена аккаунта #{account_id} обновлена: {amount:.2f}" + (" (тестовый режим)" if test_mode else ""))
        except (ValueError, TypeError):
            await message.answer("Формат: /price ID ЦЕНА")

    @router.message(Command("lot"))
    async def lot(message: Message) -> None:
        if not admin(message): return
        try:
            _, idx, value = (message.text or "").split(maxsplit=2)
            account_id = int(idx)
            normalized = value.lower()
            if normalized not in ("on", "off", "вкл", "выкл"):
                raise ValueError("используйте on или off")
            active = normalized in ("on", "вкл")
            row = db.one("SELECT l.external_lot_id FROM valorant_accounts a JOIN lots l USING(lot_id) WHERE a.account_id=?", (account_id,))
            if not row:
                raise ValueError("аккаунт не найден")
            if not test_mode and not row["external_lot_id"]:
                raise ValueError("сначала привяжите FunPay-лот командой /bind")
            if active:
                current = db.one("SELECT status FROM valorant_accounts WHERE account_id=?", (account_id,))
                if current["status"] != "available":
                    raise ValueError("нельзя включить лот с активной арендой или ошибкой отзыва доступа")
            if active and row["external_lot_id"]:
                await adapter.set_lot_active(str(row["external_lot_id"]), True)
            elif not active and row["external_lot_id"]:
                await adapter.set_lot_active(str(row["external_lot_id"]), False)
            valorant.set_active(account_id, active)
            await message.answer(f"Лот #{account_id}: {'включён' if active else 'выключен'}.")
        except ValueError as exc:
            await message.answer(f"Не удалось изменить лот: {exc}. Формат: /lot ID on|off")

    @router.message(Command("bind"))
    async def bind(message: Message) -> None:
        if not admin(message): return
        try:
            _, account_raw, url = (message.text or "").split(maxsplit=2)
            account_id = int(account_raw)
            row = db.one("SELECT lot_id FROM valorant_accounts WHERE account_id=?", (account_id,))
            if not row: raise ValueError("аккаунт не найден")
            lot = await adapter.inspect_lot_url(url)
            db.execute("UPDATE lots SET external_lot_id=?,category_id=?,subcategory_id=?,order_match=?,title=?,price=? WHERE lot_id=?",
                       (lot["lot_id"], lot["category_id"], lot["node_id"], lot["title"], lot["title"], lot["price"], row["lot_id"]))
            valorant.set_price(account_id, float(lot["price"]))
            await message.answer(f"Лот привязан к Valorant #{account_id}: {lot['title']}\nFunPay ID: {lot['lot_id']}\nЦена: {lot['price']:.2f}")
        except Exception as exc:
            await message.answer(f"Формат: /bind ID ССЫЛКА_НА_ЛОТ\nНапример: /bind 1 https://funpay.com/lots/offerEdit?node=612&offer=32939245\nОшибка: {exc}")

    @router.message(Command("delivery"))
    async def delivery(message: Message) -> None:
        if not admin(message): return
        try:
            _, account_raw, text = (message.text or "").split(maxsplit=2)
            account_id = int(account_raw)
            row = db.one("SELECT lot_id FROM valorant_accounts WHERE account_id=?", (account_id,))
            if not row: raise ValueError("аккаунт не найден")
            db.execute("UPDATE lots SET delivery_text=? WHERE lot_id=?", (text, row["lot_id"]))
            await message.answer(f"Текст сообщения покупателю для аккаунта #{account_id} сохранён.")
        except (ValueError, TypeError) as exc:
            await message.answer(f"Формат: /delivery ID текст сообщения. {exc}")

    @router.message(Command("save_qr_profile"))
    async def save_qr_profile(message: Message) -> None:
        if not admin(message):
            return
        if not valorant.qr_approver:
            await message.answer("Waydroid отключён (WAYDROID_ENABLED=0).")
            return
        try:
            _, idx = (message.text or "").split(maxsplit=1)
            account_id = int(idx)
            await valorant.qr_approver.save_profile(account_id)
            await message.answer(f"Текущая сессия Riot Mobile сохранена как профиль для аккаунта #{account_id}.")
        except Exception as exc:
            await message.answer(f"Формат: /save_qr_profile ID\nОшибка: {exc}")


    @router.message(F.photo | F.document)
    async def receive_qr_screenshot(message: Message) -> None:
        if not admin(message):
            return
        if qr_lock.locked():
            await message.answer("Уже обрабатываю предыдущий скриншот. Подожди немного.")
            return
        file_id = None
        file_size = None
        if message.photo:
            file_id = message.photo[-1].file_id
            file_size = message.photo[-1].file_size
        elif message.document and (message.document.mime_type or "").startswith("image/"):
            file_id = message.document.file_id
            file_size = message.document.file_size
        if not file_id:
            await message.answer("Пришли скриншот как изображение или PNG/JPG-файл.")
            return
        if file_size and file_size > 15 * 1024 * 1024:
            await message.answer("Файл слишком большой. Максимальный размер — 15 МБ.")
            return

        async with qr_lock:
            status = await message.answer("Ищу QR-код на скриншоте…")
            try:
                telegram_file = await message.bot.get_file(file_id)
                stream = await message.bot.download_file(telegram_file.file_path)
                image_bytes = stream.read()
                if len(image_bytes) > 15 * 1024 * 1024:
                    await status.edit_text("Файл слишком большой. Максимальный размер — 15 МБ.")
                    return
                qr_png = extract_qr_crop(image_bytes)
                if qr_png is None:
                    await status.edit_text("QR-код не найден. Пришли скриншот с кодом целиком и без размытия.")
                    return
                if valorant.qr_approver:
                    caption_raw = (message.caption or "").strip()
                    target_acc_id = int(caption_raw) if caption_raw.isdigit() else None
                    label = f" (аккаунт #{target_acc_id})" if target_acc_id else ""
                    await status.edit_text(f"QR найден. Подтверждаю вход через Riot Mobile{label}…")
                    screen_png = await valorant.qr_approver.approve(qr_png, account_id=target_acc_id)
                    await message.answer_photo(
                        BufferedInputFile(screen_png or qr_png, filename="qr-result.png"),
                        caption=f"Готово! Команды подтверждения входа отправлены в Riot Mobile{label}.",
                    )
                else:
                    await message.answer_photo(
                        BufferedInputFile(qr_png, filename="qr-crop.png"),
                        caption="QR найден и обрезан. Автоподтверждение Waydroid выключено (WAYDROID_ENABLED=0).",
                    )
                await status.delete()

            except Exception:
                log.exception("QR screenshot processing failed")
                await status.edit_text("Не получилось обработать изображение. Проверь файл и попробуй ещё раз.")
    return router


def _settings_text(db: Database) -> str:
    bump_enabled = db.get_setting("auto_bump_enabled", "1") == "1"
    interval_hours = max(1, int(db.get_setting("auto_bump_interval_seconds", "21600")) // 3600)
    reply_text = db.get_setting("auto_reply_text", "")
    empty_enabled = db.get_setting("auto_reply_empty", "0") == "1"
    rental_hours = db.get_setting("valorant_rental_hours", "4")
    dump_floor = db.get_setting("auto_dump_min_price", "1.00")
    dump_enabled = db.get_setting("auto_dump_enabled", "1") == "1"
    dump_interval = max(1, int(db.get_setting("auto_dump_interval_seconds", "900")) // 60)
    dump_undercut = db.get_setting("auto_dump_undercut", "1.00")
    dump_threshold = db.get_setting("auto_dump_raise_threshold_percent", "10")
    return ("⚙️ Настройки бота\n\n"
            f"Автоподнятие: {'включено' if bump_enabled else 'выключено'}\n"
            f"Интервал автоподнятия: {interval_hours} ч\n"
            f"Текст автоответа: {reply_text if reply_text else 'не задан'}\n"
            f"Ответ на пустые сообщения: {'включён' if empty_enabled else 'выключен'}\n"
            f"Длительность новой аренды: {rental_hours} ч\n"
            f"Автодамп: {'включён' if dump_enabled else 'выключен'}\n"
            f"Интервал автодампа: {dump_interval} мин\n"
            f"Шаг подрезания: {dump_undercut} ₽\n"
            f"Порог повышения при первом месте: {dump_threshold}%\n"
            f"Минимум цены автодампа: {dump_floor} ₽")


def _settings_keyboard(db: Database) -> InlineKeyboardMarkup:
    bump = "✅ Автоподнятие" if db.get_setting("auto_bump_enabled", "1") == "1" else "⛔ Автоподнятие"
    empty = "✅ Ответ на пустые" if db.get_setting("auto_reply_empty", "0") == "1" else "⛔ Ответ на пустые"
    dump = "✅ Автодамп" if db.get_setting("auto_dump_enabled", "1") == "1" else "⛔ Автодамп"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=bump, callback_data="settings:toggle_bump"),
         InlineKeyboardButton(text="⏱ Интервал", callback_data="settings:bump_interval")],
        [InlineKeyboardButton(text="💬 Текст автоответа", callback_data="settings:reply_text"),
         InlineKeyboardButton(text=empty, callback_data="settings:toggle_empty")],
        [InlineKeyboardButton(text="🎮 Длительность аренды", callback_data="settings:rental_hours")],
        [InlineKeyboardButton(text=dump, callback_data="settings:toggle_dump"),
         InlineKeyboardButton(text="🔁 Интервал", callback_data="settings:dump_interval")],
        [InlineKeyboardButton(text="➖ Шаг цены", callback_data="settings:dump_undercut"),
         InlineKeyboardButton(text="📈 Порог повышения", callback_data="settings:dump_threshold")],
        [InlineKeyboardButton(text="💰 Мин. цена автодампа", callback_data="settings:dump_min")],
        [InlineKeyboardButton(text="Закрыть", callback_data="settings:close")],
    ])
