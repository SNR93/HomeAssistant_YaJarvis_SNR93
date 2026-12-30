"""Zeroconf-обнаружение, WebSocket-сессии и обработчики HA RPC."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from dataclasses import dataclass
from typing import Any

from aiohttp import ClientError, WSMsgType
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.area_registry import async_get as async_get_area_registry
from homeassistant.helpers.device_registry import (
    async_get as async_get_device_registry,
    async_get_effective_area_id as async_get_effective_device_area_id,
)
from homeassistant.helpers.entity_registry import (
    async_get as async_get_entity_registry,
    async_get_effective_area_id as async_get_effective_entity_area_id,
)
from zeroconf import ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

from .const import (
    DOMAIN,
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    SERVICE_TYPE,
    SUPPORTED_ACTIONS,
    websocket_port_candidates,
)
from .protocol import decode_frame, validate_text

_LOGGER = logging.getLogger(__name__)


def _norm(value: str) -> str:
    value = value.casefold().replace("ё", "е")
    return re.sub(r"[^\w]+", " ", value, flags=re.UNICODE).strip()


def _area_label_matches(query: str, label: str) -> bool:
    query_words = _norm(query).split()
    label_words = _norm(label).split()
    if not query_words or not label_words:
        return False
    suffixes = ("иями", "ями", "ами", "ого", "ему", "ому", "ую", "юю", "ая", "яя", "ое", "ее", "ые", "ие", "ой", "ей", "ый", "ий", "ом", "ем", "ах", "ях", "ы", "и", "а", "я", "у", "ю", "е")

    def stem(word: str) -> str:
        for suffix in suffixes:
            if len(word) - len(suffix) >= 3 and word.endswith(suffix):
                return word[:-len(suffix)]
        return word

    if _norm(query) in _norm(label):
        return True
    return all(any(stem(word) == stem(candidate) for candidate in label_words) for word in query_words)


def _websocket_url(host: str, port: int) -> str:
    """Форматировать URL с поддержкой IPv6-адресов."""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"ws://{host}:{port}/v1/ws"


@dataclass
class Speaker:
    device_id: str
    name: str
    model: str
    host: str
    port: int
    available: bool = False
    task: asyncio.Task[None] | None = None
    socket: Any = None
    send_lock: asyncio.Lock | None = None
    request_counter: int = 0
    pending: dict[str, asyncio.Future[dict[str, Any]]] | None = None
    write_lock: asyncio.Lock | None = None
    queued_notifications: int = 0
    connection_error_logged: bool = False
    connected_port: int | None = None


class SpeakerManager:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.speakers: dict[str, Speaker] = {}
        self._entities: set[str] = set()
        self._browser: AsyncServiceBrowser | None = None
        self._closed = False
        self._platform_add: Any = None

    async def async_start(self) -> None:
        device_id = self.entry.data.get("device_id")
        if device_id:
            self.add_speaker(
                device_id,
                self.entry.data.get("name") or f"YaJarvis {device_id[:8]}",
                self.entry.data.get("model", ""),
                self.entry.data["host"],
                self.entry.data["port"],
            )
            return

        from homeassistant.components import zeroconf

        zc = await zeroconf.async_get_instance(self.hass)
        self._browser = AsyncServiceBrowser(zc, [SERVICE_TYPE], handlers=[self._service_changed])

    async def async_stop(self) -> None:
        self._closed = True
        if self._browser:
            await self._browser.async_cancel()
            self._browser = None
        for speaker in self.speakers.values():
            if speaker.task:
                speaker.task.cancel()
        tasks = [speaker.task for speaker in self.speakers.values() if speaker.task]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.speakers.clear()

    @callback
    def _service_changed(
        self,
        zeroconf: Any,
        service_type: str,
        name: str,
        state_change: ServiceStateChange,
    ) -> None:
        if state_change is ServiceStateChange.Removed:
            return
        self.hass.async_create_task(self._resolve_service(zeroconf, service_type, name))

    async def _resolve_service(self, zc: Any, service_type: str, name: str) -> None:
        info = AsyncServiceInfo(service_type, name)
        try:
            if not await info.async_request(zc, 3000):
                return
            props = info.properties
            device_id = props.get(b"id", b"").decode("utf-8", "replace").strip()
            device_name = props.get(b"name", b"").decode("utf-8", "replace").strip()
            model = props.get(b"model", b"").decode("utf-8", "replace").strip()
            if not device_id or props.get(b"protocol") != b"1" or not info.port:
                return
            addresses = info.parsed_scoped_addresses()
            host = next((address for address in addresses if ":" not in address), None) or (addresses[0] if addresses else None)
            if not host:
                return
            if not self._is_already_configured(device_id):
                return
            _LOGGER.info(
                "Обнаружена колонка YaJarvis «%s»: WebSocket ws://%s:%s/v1/ws "
                "(стандартный порт %s)",
                device_name or f"YaJarvis {device_id[:8]}",
                host,
                info.port,
                websocket_port_candidates(info.port)[0],
            )
            self.add_speaker(device_id, device_name or f"YaJarvis {device_id[:8]}", model, host, info.port)
        except (OSError, ValueError) as err:
            _LOGGER.debug("Ошибка чтения объявления YaJarvis: %s", err)

    def _is_already_configured(self, device_id: str) -> bool:
        """Разрешить старой общей записи только ранее добавленные колонки."""
        if self.entry.data.get("first_device_id") == device_id:
            return True
        registry = async_get_device_registry(self.hass)
        return registry.async_get_device_by_identifier((DOMAIN, device_id), self.entry.entry_id) is not None

    @callback
    def add_speaker(self, device_id: str, name: str, model: str, host: str, port: int) -> None:
        if self._closed:
            return
        speaker = self.speakers.get(device_id)
        if speaker is None:
            speaker = Speaker(device_id, name, model, host, port, send_lock=asyncio.Lock(), pending={}, write_lock=asyncio.Lock())
            self.speakers[device_id] = speaker
            if self._platform_add:
                self._add_entity(device_id)
        else:
            speaker.name, speaker.model = name, model
            if (speaker.host, speaker.port) != (host, port):
                speaker.host, speaker.port = host, port
                if speaker.task:
                    speaker.task.cancel()
        if speaker.task is None or speaker.task.done():
            speaker.task = self.hass.async_create_task(self._connection_loop(speaker))

    @callback
    def register_platform(self, async_add_entities: Any) -> None:
        self._platform_add = async_add_entities
        for device_id in self.speakers:
            self._add_entity(device_id)

    @callback
    def _add_entity(self, device_id: str) -> None:
        if device_id not in self._entities and self._platform_add:
            from .notify import YaJarvisNotifyEntity
            self._entities.add(device_id)
            self._platform_add([YaJarvisNotifyEntity(self, device_id)])

    async def _connection_loop(self, speaker: Speaker) -> None:
        delay = 1.0
        while not self._closed:
            ports = websocket_port_candidates(speaker.port)
            last_error: Exception | None = None
            try:
                for index, port in enumerate(ports):
                    endpoint = _websocket_url(speaker.host, port)
                    try:
                        _LOGGER.info(
                            "Подключаюсь к WebSocket колонки «%s»: %s",
                            speaker.name,
                            endpoint,
                        )
                        await self._run_websocket_session(speaker, port)
                        last_error = None
                        speaker.connection_error_logged = False
                        delay = 1.0
                        break
                    except asyncio.CancelledError:
                        raise
                    except (ClientError, asyncio.TimeoutError, ValueError, OSError) as err:
                        last_error = err
                        if index + 1 < len(ports):
                            _LOGGER.info(
                                "WebSocket на порту %s не подошёл для «%s» (%s); "
                                "пробую объявленный mDNS порт %s",
                                port,
                                speaker.name,
                                err,
                                ports[index + 1],
                            )
                            continue
                    except Exception as err:
                        last_error = err
                        _LOGGER.exception(
                            "Непредвиденная ошибка WebSocket-цикла для колонки «%s» на %s",
                            speaker.name,
                            endpoint,
                        )
                        if index + 1 < len(ports):
                            continue
                if last_error is not None and not speaker.connection_error_logged:
                    _LOGGER.warning(
                        "Не удалось подключиться к WebSocket YaJarvis «%s» "
                        "(адрес %s, порты %s): %s",
                        speaker.name,
                        speaker.host,
                        ", ".join(str(port) for port in ports),
                        last_error,
                    )
                    speaker.connection_error_logged = True
            finally:
                speaker.socket = None
                speaker.available = False
                speaker.connected_port = None
                for future in (speaker.pending or {}).values():
                    if not future.done():
                        future.set_exception(RuntimeError("Соединение с колонкой потеряно"))
                if speaker.pending is not None:
                    speaker.pending.clear()
            await self._refresh_entities()
            await asyncio.sleep(min(60, delay) * random.uniform(0.85, 1.15))
            delay = min(60, delay * 2)

    def websocket_url(self, speaker: Speaker, port: int | None = None) -> str:
        """Вернуть адрес WebSocket для сущности и журнала."""
        return _websocket_url(speaker.host, port or speaker.connected_port or speaker.port)

    async def _run_websocket_session(self, speaker: Speaker, port: int) -> None:
        session = async_get_clientsession(self.hass)
        websocket = await asyncio.wait_for(
            session.ws_connect(
                _websocket_url(speaker.host, port),
                heartbeat=30,
                receive_timeout=40,
                max_msg_size=MAX_MESSAGE_BYTES,
                compress=0,
            ),
            timeout=10,
        )
        async with websocket:
            speaker.socket = websocket
            request_id = "ha:info"
            await websocket.send_json({"v": 1, "id": request_id, "type": "request", "method": "speaker.info", "params": {}})
            info = await asyncio.wait_for(websocket.receive_json(), timeout=5)
            if info.get("id") != request_id or info.get("ok") is not True or info.get("result", {}).get("device_id") != speaker.device_id:
                raise ValueError("Несовпадение ID или версии устройства")
            if info["result"].get("protocol") != PROTOCOL_VERSION:
                raise ValueError("Несовместимая версия протокола")
            speaker.connected_port = port
            speaker.available = True
            speaker.connection_error_logged = False
            _LOGGER.info(
                "WebSocket колонки «%s» подключён: %s",
                speaker.name,
                _websocket_url(speaker.host, port),
            )
            await self._refresh_entities()
            request_tasks: set[asyncio.Task[None]] = set()
            try:
                async for message in websocket:
                    if message.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                        break
                    if message.type == WSMsgType.TEXT:
                        try:
                            envelope = decode_frame(message.data)
                        except (json.JSONDecodeError, ValueError):
                            await websocket.close()
                            break
                        if envelope["type"] == "response":
                            await self._handle_message(speaker, websocket, message.data)
                            continue
                        if len(request_tasks) >= 8:
                            async with speaker.write_lock:
                                await websocket.send_json({
                                    "v": 1,
                                    "id": envelope["id"],
                                    "type": "response",
                                    "ok": False,
                                    "error": {"code": "BUSY", "message": "Слишком много одновременных запросов"},
                                })
                            continue
                        task = self.hass.async_create_task(self._handle_message(speaker, websocket, message.data))
                        request_tasks.add(task)
                        task.add_done_callback(request_tasks.discard)
                    elif message.type == WSMsgType.BINARY:
                        break
            finally:
                for task in request_tasks:
                    task.cancel()
                if request_tasks:
                    await asyncio.gather(*request_tasks, return_exceptions=True)
                speaker.socket = None
                speaker.available = False
                speaker.connected_port = None

    async def send_text(self, device_id: str, text: str) -> None:
        speaker = self.speakers.get(device_id)
        if not speaker or not speaker.available or not speaker.socket:
            raise RuntimeError("Колонка YaJarvis недоступна")
        try:
            validate_text(text)
        except ValueError as err:
            raise ValueError("Текст должен содержать от 1 до 2000 символов") from err
        if speaker.queued_notifications >= 4:
            raise RuntimeError("Очередь уведомлений YaJarvis заполнена")
        speaker.queued_notifications += 1
        expires_at = asyncio.get_running_loop().time() + 60
        try:
            async with speaker.send_lock:
                if asyncio.get_running_loop().time() > expires_at:
                    raise RuntimeError("Уведомление устарело в очереди")
                if not speaker.available or not speaker.socket:
                    raise RuntimeError("Колонка YaJarvis недоступна")
                speaker.request_counter += 1
                request_id = f"ha:{speaker.request_counter}"
                future = asyncio.get_running_loop().create_future()
                assert speaker.pending is not None
                speaker.pending[request_id] = future
                try:
                    async with speaker.write_lock:
                        await speaker.socket.send_json({"v": 1, "id": request_id, "type": "request", "method": "speaker.say", "params": {"text": text}})
                    response = await asyncio.wait_for(future, timeout=7)
                    if response.get("ok") is not True:
                        error = response.get("error", {})
                        raise RuntimeError(error.get("message", "YaJarvis не принял уведомление"))
                except Exception:
                    speaker.pending.pop(request_id, None)
                    raise
        finally:
            speaker.queued_notifications -= 1

    async def _handle_message(self, speaker: Speaker, websocket: Any, raw: str) -> None:
        try:
            message = decode_frame(raw)
        except (json.JSONDecodeError, ValueError):
            await websocket.close()
            return
        if message.get("type") == "response" and message.get("v") == 1:
            request_id = message.get("id")
            future = (speaker.pending or {}).pop(request_id, None) if isinstance(request_id, str) else None
            if future and not future.done():
                future.set_result(message)
            return
        if message.get("type") != "request" or message.get("v") != 1:
            return
        request_id = message.get("id", "")
        if not isinstance(request_id, str) or not request_id.startswith("speaker:"):
            return
        method, params = message.get("method"), message.get("params") or {}
        try:
            if not isinstance(params, dict):
                raise RpcError("BAD_REQUEST", "Параметры должны быть JSON-объектом")
            if method == "ha.search":
                result = await self._search(params, speaker)
            elif method == "ha.state":
                result = await self._states(params)
            elif method == "ha.action":
                result = await self._action(params)
            else:
                raise RpcError("UNSUPPORTED", "Неизвестный метод")
            response = {"v": 1, "id": request_id, "type": "response", "ok": True, "result": result}
        except RpcError as err:
            response = {"v": 1, "id": request_id, "type": "response", "ok": False, "error": {"code": err.code, "message": str(err)}}
        except Exception:
            _LOGGER.exception("Ошибка обработки Home Assistant RPC")
            response = {"v": 1, "id": request_id, "type": "response", "ok": False, "error": {"code": "INTERNAL", "message": "Внутренняя ошибка Home Assistant"}}
        async with speaker.write_lock:
            await websocket.send_json(response)

    async def _search(self, params: dict[str, Any], speaker: Speaker) -> dict[str, Any]:
        query = params.get("query", "")
        area_value = params.get("area", "")
        area_filter = _norm(area_value) if isinstance(area_value, str) else ""
        area_id_filter = params.get("area_id")
        speaker_area = params.get("speaker_area", False)
        domain_filter = params.get("domain")
        if (
            not isinstance(query, str)
            or len(query) > 200
            or not isinstance(area_value, str)
            or not isinstance(speaker_area, bool)
            or (speaker_area and (area_filter or area_id_filter is not None))
            or (area_id_filter is not None and (not isinstance(area_id_filter, str) or not area_id_filter or len(area_id_filter) > 255))
            or (domain_filter is not None and (not isinstance(domain_filter, str) or domain_filter not in {*SUPPORTED_ACTIONS, "sensor", "binary_sensor"}))
        ):
            raise RpcError("BAD_REQUEST", "Некорректные параметры поиска")
        limit = params.get("limit", 8)
        if not isinstance(limit, int) or isinstance(limit, bool): limit = 8
        limit = max(1, min(20, limit))
        entity_registry = async_get_entity_registry(self.hass)
        device_registry = async_get_device_registry(self.hass)
        area_registry = async_get_area_registry(self.hass)
        if speaker_area:
            speaker_device = device_registry.async_get_device_by_identifier(
                (DOMAIN, speaker.device_id), self.entry.entry_id
            )
            if speaker_device is None:
                return {"items": [], "truncated": False, "speaker_area_error": "device_not_found"}
            area_id_filter = async_get_effective_device_area_id(self.hass, speaker_device)
            if not area_id_filter:
                return {"items": [], "truncated": False, "speaker_area_error": "unassigned"}
        query_terms = _norm(query).split()
        rows: list[tuple[int, dict[str, Any]]] = []
        for entity in entity_registry.entities.values():
            if entity.disabled or entity.hidden_by:
                continue
            state = self.hass.states.get(entity.entity_id)
            if state is None:
                continue
            domain = entity.domain
            if domain_filter and domain != domain_filter:
                continue
            device = device_registry.async_get(entity.device_id) if entity.device_id else None
            area_id = async_get_effective_entity_area_id(self.hass, entity)
            if area_id_filter is not None and area_id != area_id_filter:
                continue
            area = area_registry.async_get_area(area_id) if area_id else None
            area_name = area.name if area else ""
            area_labels = [area_name, *(getattr(area, "aliases", ()) or () if area else ())]
            if area_filter and not any(_area_label_matches(area_filter, str(label)) for label in area_labels):
                continue
            name = entity.name or state.attributes.get("friendly_name") or entity.entity_id
            candidates = [str(name), str(state.attributes.get("friendly_name", "")), entity.entity_id]
            candidates.extend(str(alias) for alias in (getattr(entity, "aliases", ()) or ()))
            if device:
                candidates.extend([device.name or "", device.name_by_user or ""])
            candidates.append(area_name)
            haystack = _norm(" ".join(candidates))
            score = sum(3 if term in _norm(str(name)) else 1 for term in query_terms if term in haystack)
            if query_terms and score == 0:
                continue
            actions = sorted(SUPPORTED_ACTIONS.get(domain, set()))
            rows.append((score, {"entity_id": entity.entity_id, "name": str(name), "area": area_name, "area_id": area_id, "domain": domain, "state": state.state, "unit": state.attributes.get("unit_of_measurement"), "actions": actions}))
        rows.sort(key=lambda row: row[0], reverse=True)
        return {"items": [row for _, row in rows[:limit]], "truncated": len(rows) > limit}

    async def _states(self, params: dict[str, Any]) -> dict[str, Any]:
        ids = params.get("entity_ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20 or any(not isinstance(item, str) or len(item) > 255 for item in ids):
            raise RpcError("BAD_REQUEST", "entity_ids должен содержать от 1 до 20 строк")
        result = []
        for entity_id in dict.fromkeys(ids):
            state = self.hass.states.get(entity_id)
            if not state:
                result.append({"entity_id": entity_id, "status": "not_found"})
            else:
                result.append({"entity_id": entity_id, "status": "ok", "state": state.state, "unit": state.attributes.get("unit_of_measurement")})
        return {"items": result}

    async def _action(self, params: dict[str, Any]) -> dict[str, Any]:
        action, ids, data = params.get("action"), params.get("entity_ids"), params.get("data", {})
        if not isinstance(action, str) or not isinstance(ids, list) or not 1 <= len(ids) <= 20 or any(not isinstance(item, str) or len(item) > 255 for item in ids) or not isinstance(data, dict):
            raise RpcError("BAD_REQUEST", "Некорректные параметры действия")
        if len(json.dumps(data, ensure_ascii=False)) > 4096:
            raise RpcError("BAD_REQUEST", "Параметры действия слишком велики")
        entity_registry = async_get_entity_registry(self.hass)
        items = []
        for entity_id in dict.fromkeys(ids):
            entry = entity_registry.async_get(entity_id)
            state = self.hass.states.get(entity_id)
            if not entry or not state:
                items.append({"entity_id": entity_id, "status": "not_found"}); continue
            allowed = SUPPORTED_ACTIONS.get(entry.domain, set())
            if action not in allowed:
                items.append({"entity_id": entity_id, "status": "unsupported_action"}); continue
            service = action
            service_data = {"entity_id": entity_id}
            allowed_data = {
                "light": {"turn_on": {"brightness_pct", "brightness", "rgb_color", "color_temp_kelvin", "color_temp"}, "turn_off": set()},
                "switch": {"turn_on": set(), "turn_off": set()},
                "fan": {"turn_on": set(), "turn_off": set(), "set_percentage": {"percentage"}, "set_preset_mode": {"preset_mode"}},
                "climate": {"set_hvac_mode": {"hvac_mode"}, "set_temperature": {"temperature", "target_temp_high", "target_temp_low", "hvac_mode"}},
                "cover": {"open_cover": set(), "close_cover": set(), "stop_cover": set(), "set_cover_position": {"position"}},
                "vacuum": {"start": set(), "pause": set(), "stop": set(), "return_to_base": set()},
                "media_player": {"turn_on": set(), "turn_off": set(), "media_play": set(), "media_pause": set(), "volume_set": {"volume_level"}},
                "scene": {"turn_on": set()}, "script": {"turn_on": set()},
            }
            permitted = allowed_data.get(entry.domain, {}).get(action, set())
            if any(key not in permitted for key in data):
                items.append({"entity_id": entity_id, "status": "invalid_parameters"}); continue
            try:
                for key, value in data.items():
                    if key in {"brightness_pct", "percentage", "position"} and (isinstance(value, bool) or not 0 <= float(value) <= 100):
                        raise ValueError(f"{key} вне диапазона")
                    if key == "brightness" and (isinstance(value, bool) or not 0 <= int(value) <= 255):
                        raise ValueError("brightness вне диапазона")
                    if key == "volume_level" and (isinstance(value, bool) or not 0 <= float(value) <= 1):
                        raise ValueError("volume_level вне диапазона")
                    if key in {"temperature", "target_temp_high", "target_temp_low"}:
                        minimum = float(state.attributes.get("min_temp", 5))
                        maximum = float(state.attributes.get("max_temp", 40))
                        if isinstance(value, bool) or not minimum <= float(value) <= maximum:
                            raise ValueError(f"{key} вне диапазона {minimum:g}..{maximum:g}")
                    if key in {"rgb_color"} and (not isinstance(value, list) or len(value) != 3 or any(not isinstance(channel, int) or not 0 <= channel <= 255 for channel in value)):
                        raise ValueError("rgb_color должен содержать три целых значения 0..255")
                    if key == "hvac_mode" and (not isinstance(value, str) or len(value) > 40):
                        raise ValueError("Некорректный hvac_mode")
                    if key == "preset_mode" and (not isinstance(value, str) or len(value) > 40):
                        raise ValueError("Некорректный preset_mode")
                    if key in {"color_temp", "color_temp_kelvin"} and not 1000 <= int(value) <= 12000:
                        raise ValueError(f"{key} вне допустимого диапазона")
                    service_data[key] = value
            except (TypeError, ValueError, OverflowError) as err:
                items.append({"entity_id": entity_id, "status": "invalid_parameters", "error": str(err)[:160]}); continue
            try:
                await self.hass.services.async_call(entry.domain, service, service_data, blocking=True)
                items.append({"entity_id": entity_id, "status": "accepted"})
            except Exception as err:
                _LOGGER.warning("HA action %s failed for %s: %s", action, entity_id, err)
                items.append({"entity_id": entity_id, "status": "failed", "error": str(err)[:160]})
        return {"items": items}

    async def _refresh_entities(self) -> None:
        for entity in self._notify_entities():
            entity.async_write_ha_state()

    def _notify_entities(self) -> list[Any]:
        # Entities subscribe to manager availability updates directly through this set.
        return [entity for entity in getattr(self, "_entity_objects", {}).values()]


class RpcError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
