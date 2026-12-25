from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    mode: str
    telegram_token: str
    admin_id: int
    funpay_golden_key: str
    database_path: Path
    funpay_user_agent: str = ""
    funpay_poll_seconds: int = 5
    valorant_rental_hours: int = 4
    valorant_account_count: int = 10
    auto_reply_text: str = ""
    auto_bump_enabled: bool = True
    auto_bump_interval_seconds: int = 21600

    @property
    def test_mode(self) -> bool:
        return self.mode.lower() != "live"

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            mode=os.getenv("BOT_MODE", "test").strip().lower(),
            telegram_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            admin_id=int(os.getenv("TELEGRAM_ADMIN_ID", "0")),
            funpay_golden_key=os.getenv("FUNPAY_GOLDEN_KEY", "").strip(),
            database_path=Path(os.getenv("DATABASE_PATH", "./data/bot.sqlite3")),
            funpay_user_agent=os.getenv("FUNPAY_USER_AGENT", "").strip(),
            funpay_poll_seconds=max(1, int(os.getenv("FUNPAY_POLL_SECONDS", "5"))),
            valorant_rental_hours=max(1, int(os.getenv("VALORANT_RENTAL_HOURS", "4"))),
            valorant_account_count=max(1, int(os.getenv("VALORANT_ACCOUNT_COUNT", "10"))),
            auto_reply_text=os.getenv("AUTO_REPLY_TEXT", "").strip(),
            auto_bump_enabled=os.getenv("AUTO_BUMP_ENABLED", "1").strip().lower() in {"1", "true", "yes", "on"},
            auto_bump_interval_seconds=max(60, int(os.getenv("AUTO_BUMP_INTERVAL_SECONDS", "21600"))),
        )

    def validate_for_start(self) -> None:
        if self.admin_id <= 0:
            raise ValueError("Укажите TELEGRAM_ADMIN_ID (числовой Telegram ID администратора).")
        if not self.telegram_token:
            raise ValueError("Укажите TELEGRAM_BOT_TOKEN для запуска Telegram-панели.")
        if not self.test_mode and not self.funpay_golden_key:
            raise ValueError("Для BOT_MODE=live нужны TELEGRAM_BOT_TOKEN и FUNPAY_GOLDEN_KEY.")
