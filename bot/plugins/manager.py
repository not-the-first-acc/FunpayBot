from typing import Any
from bot.plugins.base import Plugin


class PluginManager:
    def __init__(self) -> None:
        self.plugins: list[Plugin] = []

    def register(self, plugin: Plugin) -> None:
        self.plugins.append(plugin)

    async def dispatch_order(self, order: dict[str, Any]) -> None:
        for plugin in self.plugins:
            await plugin.on_order_paid(order)

    async def dispatch_message(self, message: dict[str, Any]) -> None:
        for plugin in self.plugins:
            await plugin.on_message(message)
