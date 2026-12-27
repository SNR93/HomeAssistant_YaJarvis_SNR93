# Протокол YaJarvis ↔ Home Assistant

Текущая версия контракта: **1**. Один `ws://` WebSocket на устройство; HA выступает клиентом. mDNS `_yajarvis-ha._tcp.local.` объявляет колонку. Протокол предназначен для доверенного общего LAN и сам по себе не аутентифицирует собеседника.

## Формат

Каждый frame — UTF-8 JSON text до 64 КиБ. Binary frames отклоняются. `id` уникален в соединении; запросы `ha:` направлены колонке, `speaker:` — HA. Ответ содержит тот же `id`; порядок ответов не гарантируется.

```json
{"v":1,"id":"ha:1","type":"request","method":"speaker.say","params":{"text":"Анна пришла в школу"}}
{"v":1,"id":"ha:1","type":"response","ok":true,"result":{"status":"accepted"}}
```

Ошибки: `BAD_REQUEST`, `NOT_FOUND`, `AMBIGUOUS`, `UNAVAILABLE`, `UNSUPPORTED`, `BUSY`, `TIMEOUT`, `DISCONNECTED`, `INCOMPATIBLE_VERSION`, `INTERNAL`.

## Методы

| Метод | Направление | Параметры / результат |
|---|---|---|
| `speaker.info` | HA → колонка | `{}` → `protocol`, `device_id`, `name`, `model`, `supports_say` |
| `speaker.say` | HA → колонка | `{text}` → `{status:"accepted"}` после принятия ядром YaJarvis |
| `ha.search` | колонка → HA | `{query, area?, domain?, limit?}` → `{items:[...], truncated}` |
| `ha.state` | колонка → HA | `{entity_ids:[...]}` → `{items:[...]}` |
| `ha.action` | колонка → HA | `{action, entity_ids:[...], data?}` → `{items:[{entity_id,status,...}]}` |

Лимит текста: 2 000 Unicode-символов и 8 КиБ UTF-8. Лимиты поиска и списков сущностей — 20. HA вызывает только перечень доменов/действий из `custom_components/yajarvis/const.py`; произвольные сервисы, шаблоны, команды и URL не поддерживаются.

`accepted` подтверждает принятие текста штатным `say`, не завершение воспроизведения. После таймаута действие или озвучка автоматически не повторяются, поскольку первая попытка могла уже выполниться.
