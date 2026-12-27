"""Настройка интеграции и подтверждение найденных колонок YaJarvis."""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries

from .const import DOMAIN


class YaJarvisConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        """Создать менеджер обнаружения для старых и новых установок."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="YaJarvis", data={})

    async def async_step_zeroconf(self, discovery_info: Any) -> config_entries.FlowResult:
        """Показать подтверждение для найденной колонки."""
        properties = discovery_info.properties
        addresses = discovery_info.parsed_scoped_addresses()
        host = next((address for address in addresses if ":" not in address), None)
        if not host and addresses:
            host = addresses[0]
        return await self._async_step_discovered(
            {
                "device_id": _decode(properties.get(b"id")),
                "name": _decode(properties.get(b"name")),
                "model": _decode(properties.get(b"model")),
                "protocol": _decode(properties.get(b"protocol")),
                "host": host,
                "port": discovery_info.port,
            }
        )

    async def _async_step_discovered(
        self, data: dict[str, Any]
    ) -> config_entries.FlowResult:
        device_id = data.get("device_id")
        host = data.get("host")
        port = data.get("port")
        if (
            not isinstance(device_id, str)
            or not device_id
            or data.get("protocol") != "1"
            or not isinstance(host, str)
            or not host
            or not isinstance(port, int)
            or not 1 <= port <= 65535
        ):
            return self.async_abort(reason="invalid_discovery_data")

        name = data.get("name") or f"YaJarvis {device_id[:8]}"
        entry_data = {
            "device_id": device_id,
            "name": name,
            "model": data.get("model", ""),
            "host": host,
            "port": port,
        }
        self._entry_data = entry_data
        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured(updates=entry_data)
        self.context["title_placeholders"] = {"name": name}
        return self.async_show_form(step_id="confirm", description_placeholders={"name": name})

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.FlowResult:
        """Добавить колонку после подтверждения пользователем."""
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                description_placeholders=self.context.get("title_placeholders", {}),
            )
        data = self._discovery_data
        return self.async_create_entry(title=data["name"], data=data)

    @property
    def _discovery_data(self) -> dict[str, Any]:
        """Вернуть подготовленные данные найденного устройства."""
        return self._entry_data


def _decode(value: bytes | None) -> str:
    return value.decode("utf-8", "replace").strip() if value else ""
