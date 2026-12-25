from typing import Any, Awaitable, Callable

from bot.db import Database

SendMessage = Callable[[str, str], Awaitable[None]]
HelpNotify = Callable[[str, str, str], Awaitable[None]]


class AutomationPlugin:
    """Настраиваемый автоответчик. Пустой текст отключает автоответ."""
    name = "automation"

    def __init__(self, db: Database, send_message: SendMessage, reply_text: str = "",
                 notify_help: HelpNotify | None = None):
        self.db, self.send_message, self.reply_text = db, send_message, reply_text.strip()
        self.notify_help = notify_help

    async def on_order_paid(self, order: dict[str, Any]) -> None:
        return None

    async def on_message(self, message: dict[str, Any]) -> None:
        text = message.get("text", "").strip()
        if text.lower() == "!qr":
            return
        chat_id = str(message.get("chat_id", ""))
        if text.lower() == "!help":
            buyer = str(message.get("buyer", "Покупатель"))
            if chat_id and self.notify_help:
                await self.notify_help(buyer, chat_id, text)
                await self.send_message(chat_id, "Сообщил продавцу. Он подключится к диалогу FunPay.")
                self.db.execute("INSERT INTO stats(key,value) VALUES('help_requests',1) ON CONFLICT(key) DO UPDATE SET value=value+1")
            return
        reply_text = self.db.get_setting("auto_reply_text", self.reply_text).strip()
        if not text and self.db.get_setting("auto_reply_empty", "0") != "1":
            return
        if not reply_text:
            return
        if chat_id:
            await self.send_message(chat_id, reply_text)
            self.db.execute("INSERT INTO stats(key,value) VALUES('auto_replies',1) ON CONFLICT(key) DO UPDATE SET value=value+1")
