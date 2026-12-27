"""Константы интеграции."""

DOMAIN = "yajarvis"
SERVICE_TYPE = "_yajarvis-ha._tcp.local."
WEBSOCKET_PORT = 9393
PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 64 * 1024
MAX_TEXT_CHARS = 2000
PLATFORMS = ["notify"]
SUPPORTED_ACTIONS = {
    "light": {"turn_on", "turn_off"},
    "switch": {"turn_on", "turn_off"},
    "fan": {"turn_on", "turn_off", "set_percentage", "set_preset_mode"},
    "climate": {"set_hvac_mode", "set_temperature"},
    "cover": {"open_cover", "close_cover", "stop_cover", "set_cover_position"},
    "vacuum": {"start", "pause", "stop", "return_to_base"},
    "media_player": {"turn_on", "turn_off", "media_play", "media_pause", "volume_set"},
    "scene": {"turn_on"},
    "script": {"turn_on"},
}


def websocket_port_candidates(advertised_port: int) -> tuple[int, ...]:
    """Поставить стандартный порт первым, сохранив порт из mDNS как fallback."""
    if not 1 <= advertised_port <= 65535:
        return (WEBSOCKET_PORT,)
    return tuple(dict.fromkeys((WEBSOCKET_PORT, advertised_port)))
