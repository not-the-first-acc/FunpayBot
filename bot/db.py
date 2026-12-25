import sqlite3
from pathlib import Path
from typing import Any


class Database:
    def __init__(self, path: Path):
        self.path = path
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._schema()

    def _schema(self) -> None:
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS lots (
            lot_id TEXT PRIMARY KEY, title TEXT NOT NULL, price REAL NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1, external_lot_id INTEGER,
            category_id INTEGER, subcategory_id INTEGER, order_match TEXT NOT NULL DEFAULT '',
            delivery_text TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS valorant_accounts (
            account_id INTEGER PRIMARY KEY, lot_id TEXT NOT NULL UNIQUE,
            price REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'available'
                CHECK(status IN ('available','reserved','revoking','error')),
            order_id TEXT, buyer TEXT, rented_until INTEGER, qr_requested_at INTEGER,
            last_error TEXT
        );
        CREATE TABLE IF NOT EXISTS processed_orders (
            order_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS sales (
            order_id TEXT PRIMARY KEY, lot_id TEXT NOT NULL DEFAULT '', buyer TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '', price REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS stats (
            key TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS qr_requests (
            chat_id TEXT PRIMARY KEY, buyer TEXT NOT NULL, account_id INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('waiting','received','approved','expired','error')),
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            level TEXT NOT NULL, event TEXT NOT NULL, details TEXT NOT NULL DEFAULT ''
        );
        """)
        # Additive migration for databases created by earlier project revisions.
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(lots)")}
        for name, declaration in (
            ("external_lot_id", "INTEGER"), ("category_id", "INTEGER"),
            ("subcategory_id", "INTEGER"), ("order_match", "TEXT NOT NULL DEFAULT ''"),
            ("delivery_text", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in columns:
                self.conn.execute(f"ALTER TABLE lots ADD COLUMN {name} {declaration}")
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_lots_external_lot_id "
                          "ON lots(external_lot_id) WHERE external_lot_id IS NOT NULL")
        self.conn.commit()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return cur

    def one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def log(self, level: str, event: str, details: str = "") -> None:
        self.execute("INSERT INTO audit_log(level,event,details) VALUES(?,?,?)", (level, event, details[:2000]))

    def get_setting(self, key: str, default: str = "") -> str:
        row = self.one("SELECT value FROM app_settings WHERE key=?", (key,))
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.execute("INSERT INTO app_settings(key,value) VALUES(?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP",
                     (key, str(value)))

    def close(self) -> None:
        self.conn.close()
