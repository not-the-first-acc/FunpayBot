from typing import Protocol, Any


class Plugin(Protocol):
    name: str
    async def on_order_paid(self, order: dict[str, Any]) -> None: ...
    async def on_message(self, message: dict[str, Any]) -> None: ...
