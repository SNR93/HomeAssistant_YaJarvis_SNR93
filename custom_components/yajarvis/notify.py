"""Notify-сущность для каждой автоматически найденной колонки."""

from __future__ import annotations

from typing import Any

from homeassistant.components.notify import NotifyEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo

from .const import DOMAIN
from .connection import SpeakerManager


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: Any) -> None:
    manager: SpeakerManager = hass.data[DOMAIN][entry.entry_id]
    manager.register_platform(async_add_entities)


class YaJarvisNotifyEntity(NotifyEntity):
    _attr_has_entity_name = True
    _attr_name = "Голосовое уведомление"

    def __init__(self, manager: SpeakerManager, device_id: str) -> None:
        self.manager = manager
        self.device_id = device_id
        self._attr_unique_id = f"{device_id}_say"
        manager._entity_objects = getattr(manager, "_entity_objects", {})
        manager._entity_objects[device_id] = self

    @property
    def available(self) -> bool:
        speaker = self.manager.speakers.get(self.device_id)
        return bool(speaker and speaker.available)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        speaker = self.manager.speakers.get(self.device_id)
        if speaker is None:
            return {}
        return {
            "websocket_url": self.manager.websocket_url(speaker),
            "advertised_port": speaker.port,
            "connected_port": speaker.connected_port,
        }

    @property
    def device_info(self) -> DeviceInfo:
        speaker = self.manager.speakers[self.device_id]
        return DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            name=speaker.name,
            manufacturer="YaJarvis",
            model=speaker.model or None,
        )

    async def async_send_message(self, message: str, title: str | None = None, target: list[str] | None = None, data: dict[str, Any] | None = None) -> None:
        await self.manager.send_text(self.device_id, message)
