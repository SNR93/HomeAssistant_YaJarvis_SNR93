"""Настройка интеграции и автоматическое обнаружение колонок по Zeroconf."""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries

from .const import DOMAIN


class YaJarvisConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        """Создать запись интеграции из интерфейса Home Assistant."""
        if user_input is None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            return self.async_show_form(step_id="user")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="YaJarvis", data={})

    async def async_step_zeroconf(self, discovery_info: Any) -> config_entries.FlowResult:
        properties = discovery_info.properties
        device_id = properties.get(b"id", b"").decode("utf-8", "replace").strip()
        name = properties.get(b"name", b"").decode("utf-8", "replace").strip()
        protocol = properties.get(b"protocol", b"").decode("ascii", "ignore")
        if not device_id or protocol != "1":
            return self.async_abort(reason="invalid_discovery_data")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": name or "YaJarvis"}
        return self.async_create_entry(
            title="YaJarvis",
            data={"first_device_id": device_id, "first_name": name},
        )

