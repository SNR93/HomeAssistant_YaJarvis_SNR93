use std::{collections::HashMap, path::PathBuf, sync::{Arc, atomic::{AtomicU64, Ordering}}, time::Duration};

use futures_util::{SinkExt, StreamExt};
use jarvis_plugin_sdk::{Plugin, Response, Value, json, process};
use mdns_sd::{ServiceDaemon, ServiceInfo};
use tokio::{net::{TcpListener, UdpSocket}, sync::{Mutex, Semaphore, mpsc, oneshot, watch}};
use tokio_tungstenite::{accept_async, tungstenite::Message};
use uuid::Uuid;

const SERVICE_TYPE: &str = "_yajarvis-ha._tcp.local.";
const WEBSOCKET_PORT: u16 = 9393;
const MAX_MESSAGE_BYTES: usize = 64 * 1024;
const MAX_TEXT_CHARS: usize = 2000;

struct HomeAssistantPlugin {
    device_id: String,
    rpc: Arc<RpcState>,
    stop: watch::Sender<bool>,
}

struct RpcState {
    outgoing: Mutex<Option<mpsc::Sender<Value>>>,
    pending: Mutex<HashMap<String, oneshot::Sender<Value>>>,
    counter: AtomicU64,
    slots: Semaphore,
}

impl RpcState {
    async fn call(&self, method: &str, params: Value, timeout: Duration) -> Result<Value, String> {
        let _slot = self.slots.try_acquire().map_err(|_| "Колонка занята, повторите запрос позже".to_owned())?;
        let tx = self.outgoing.lock().await.clone().ok_or_else(|| "Home Assistant не подключён".to_owned())?;
        let id = format!("speaker:{}", self.counter.fetch_add(1, Ordering::Relaxed));
        let (sender, receiver) = oneshot::channel();
        self.pending.lock().await.insert(id.clone(), sender);
        if tx.send(json!({"v":1,"id":id,"type":"request","method":method,"params":params})).await.is_err() {
            self.pending.lock().await.remove(&id);
            return Err("Соединение с Home Assistant потеряно".into());
        }
        let response = match tokio::time::timeout(timeout, receiver).await {
            Ok(Ok(response)) => response,
            Ok(Err(_)) => { self.pending.lock().await.remove(&id); return Err("Соединение с Home Assistant потеряно".into()); }
            Err(_) => { self.pending.lock().await.remove(&id); return Err("Таймаут Home Assistant; результат действия может быть неизвестен".into()); }
        };
        if response["ok"] == true { Ok(response["result"].clone()) }
        else { Err(response["error"]["message"].as_str().unwrap_or("Ошибка Home Assistant").to_owned()) }
    }
}

impl Plugin for HomeAssistantPlugin {
    fn tools(&self) -> Vec<Value> {
        vec![
            json!({"type":"function","name":"yaha_search","description":"Найти доступные устройства Home Assistant по названию, типу и комнате.","parameters":{"type":"object","properties":{"query":{"type":"string"},"area":{"type":"string"},"domain":{"type":"string"},"limit":{"type":"integer","minimum":1,"maximum":20}},"required":["query"]}}),
            json!({"type":"function","name":"yaha_state","description":"Получить актуальное состояние одной или нескольких найденных сущностей Home Assistant.","parameters":{"type":"object","properties":{"entity_ids":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":20}},"required":["entity_ids"]}}),
            json!({"type":"function","name":"yaha_action","description":"Выполнить допустимое действие Home Assistant для найденных сущностей.","parameters":{"type":"object","properties":{"action":{"type":"string"},"entity_ids":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":20},"data":{"type":"object"}},"required":["action","entity_ids"]}}),
        ]
    }

    fn request(&self, method: &str, params: Value) -> Response<'_> {
        let rpc_state = self.rpc.clone();
        let method = method.to_owned();
        Box::pin(async move {
            if method != "tool" {
                return Ok(Value::Null);
            }
            let name = params["name"].as_str().unwrap_or_default();
            let (rpc, arguments) = match name {
                "yaha_search" => ("ha.search", params["arguments"].clone()),
                "yaha_state" => ("ha.state", params["arguments"].clone()),
                "yaha_action" => ("ha.action", params["arguments"].clone()),
                _ => return Err("Неизвестный инструмент Home Assistant".into()),
            };
            let timeout = if rpc == "ha.action" { Duration::from_secs(12) } else { Duration::from_secs(5) };
            rpc_state.call(rpc, arguments, timeout).await
        })
    }

    fn stop(&self) {
        let _ = self.stop.send(true);
        eprintln!("Home Assistant plugin stopped ({})", self.device_id);
    }
}

fn persisted_id(data_dir: &PathBuf) -> Result<String, String> {
    std::fs::create_dir_all(data_dir).map_err(|e| format!("Не удалось создать каталог данных: {e}"))?;
    let path = data_dir.join("device_id");
    if let Ok(value) = std::fs::read_to_string(&path) {
        let value = value.trim();
        if Uuid::parse_str(value).is_ok() { return Ok(value.to_owned()); }
    }
    let value = Uuid::new_v4().to_string();
    std::fs::write(path, &value).map_err(|e| format!("Не удалось сохранить ID колонки: {e}"))?;
    Ok(value)
}

async fn run_listener(device_id: String, name: String, model: String, host: process::HostLink, rpc_state: Arc<RpcState>, mut stop: watch::Receiver<bool>) {
    let probe = match UdpSocket::bind("0.0.0.0:0").await {
        Ok(socket) => socket,
        Err(error) => { eprintln!("interface probe failed: {error}"); return; }
    };
    if let Err(error) = probe.connect("224.0.0.251:5353").await { eprintln!("interface selection failed: {error}"); return; }
    let bind_ip = match probe.local_addr() { Ok(address) => address.ip(), Err(error) => { eprintln!("interface address failed: {error}"); return; } };
    let std::net::IpAddr::V4(bind_ip) = bind_ip else { eprintln!("No IPv4 LAN interface available"); return; };
    if !bind_ip.is_private() { eprintln!("No private LAN interface available"); return; }
    let listener = match TcpListener::bind((bind_ip, WEBSOCKET_PORT)).await {
        Ok(listener) => listener,
        Err(port_error) => {
            eprintln!("WebSocket port {WEBSOCKET_PORT} unavailable, selecting a free port: {port_error}");
            match TcpListener::bind((bind_ip, 0)).await {
                Ok(listener) => listener,
                Err(error) => { eprintln!("Home Assistant listener bind failed: {error}"); return; }
            }
        }
    };
    let port = match listener.local_addr() { Ok(address) => address.port(), Err(error) => { eprintln!("listener address failed: {error}"); return; } };
    let properties = [
        ("id", device_id.as_str()), ("name", name.as_str()), ("model", model.as_str()), ("protocol", "1"),
    ];
    let service = match ServiceInfo::new(SERVICE_TYPE, &device_id, &format!("yajarvis-{}.local.", &device_id[..8]), std::net::IpAddr::V4(bind_ip), port, &properties[..]) {
        Ok(service) => service,
        Err(error) => { eprintln!("mDNS service creation failed: {error}"); return; }
    };
    let service_name = service.get_fullname().to_owned();
    let daemon = match ServiceDaemon::new() { Ok(daemon) => daemon, Err(error) => { eprintln!("mDNS daemon failed: {error}"); return; } };
    if let Err(error) = daemon.register(service) { eprintln!("mDNS registration failed: {error}"); return; }
    let slots = Arc::new(Semaphore::new(1));
    let say_slot = Arc::new(Semaphore::new(1));
    loop {
        let accepted = tokio::select! {
            _ = stop.changed() => break,
            result = listener.accept() => result,
        };
        let (stream, _) = match accepted { Ok(pair) => pair, Err(error) => { eprintln!("listener accept failed: {error}"); continue; } };
        let permit = match slots.clone().try_acquire_owned() { Ok(permit) => permit, Err(_) => { drop(stream); continue; } };
        let id = device_id.clone(); let label = name.clone(); let kernel = host.clone();
        let bridge = rpc_state.clone();
        let say_gate = say_slot.clone();
        let speaker_model = model.clone();
        tokio::spawn(async move {
            let _permit = permit;
            let mut socket = match accept_async(stream).await { Ok(socket) => socket, Err(error) => { eprintln!("websocket handshake failed: {error}"); return; } };
            let (out_tx, mut out_rx) = mpsc::channel::<Value>(8);
            *bridge.outgoing.lock().await = Some(out_tx.clone());
            loop {
                tokio::select! {
                    incoming = socket.next() => {
                        let Some(Ok(frame)) = incoming else { break; };
                        if frame.is_close() { break; }
                        if frame.is_ping() { if socket.send(Message::Pong(frame.into_data())).await.is_err() { break; } continue; }
                        if !frame.is_text() { let _ = socket.close(None).await; break; }
                        let bytes = frame.into_data();
                        if bytes.len() > MAX_MESSAGE_BYTES { let _ = socket.close(None).await; break; }
                        let request: Value = match serde_json::from_slice(&bytes) { Ok(value) => value, Err(_) => { let _ = socket.close(None).await; break; } };
                        if request["v"] != 1 { let _ = socket.close(None).await; break; }
                        if request["id"].as_str().is_none_or(|value| value.is_empty() || value.len() > 128) {
                            let _ = socket.close(None).await;
                            break;
                        }
                        if request["type"] == "response" {
                            let rpc_id = request["id"].as_str().unwrap_or_default().to_owned();
                            if let Some(waiter) = bridge.pending.lock().await.remove(&rpc_id) { let _ = waiter.send(request); }
                            continue;
                        }
                        if request["type"] != "request" { let _ = socket.close(None).await; break; }
                        let rpc_id = request["id"].as_str().unwrap_or_default().to_owned();
                        let method = request["method"].as_str().unwrap_or_default();
                        let params = &request["params"];
                        let result = match method {
                            "speaker.info" => Ok(json!({"protocol":1,"device_id":id.clone(),"name":label.clone(),"model":speaker_model.clone(),"supports_say":true})),
                            "speaker.say" => {
                                let text = params["text"].as_str().unwrap_or_default();
                                if text.trim().is_empty() || text.chars().count() > MAX_TEXT_CHARS || text.len() > 8192 {
                                    Err(("BAD_REQUEST", "Текст должен содержать от 1 до 2000 символов".to_owned()))
                                } else {
                                    let permit = match say_gate.clone().try_acquire_owned() {
                                        Ok(permit) => permit,
                                        Err(_) => {
                                            let response = json!({"v":1,"id":rpc_id,"type":"response","ok":false,"error":{"code":"BUSY","message":"Уже выполняется озвучивание"}});
                                            if socket.send(Message::Text(response.to_string().into())).await.is_err() { break; }
                                            continue;
                                        }
                                    };
                                    let tx = out_tx.clone();
                                    let request_id = rpc_id;
                                    let text = text.to_owned();
                                    let kernel = kernel.clone();
                                    tokio::spawn(async move {
                                        let _permit = permit;
                                        let response = match kernel.call("say", json!({"text":text}), Duration::from_secs(5)).await {
                                            Ok(_) => json!({"v":1,"id":request_id,"type":"response","ok":true,"result":{"status":"accepted"}}),
                                            Err(error) => json!({"v":1,"id":request_id,"type":"response","ok":false,"error":{"code":"INTERNAL","message":error}}),
                                        };
                                        let _ = tx.send(response).await;
                                    });
                                    continue;
                                }
                            }
                            _ => Err(("UNSUPPORTED", "Неизвестный метод протокола".to_owned())),
                        };
                        let response = match result {
                            Ok(value) => json!({"v":1,"id":rpc_id,"type":"response","ok":true,"result":value}),
                            Err((code, message)) => json!({"v":1,"id":rpc_id,"type":"response","ok":false,"error":{"code":code,"message":message}}),
                        };
                        if socket.send(Message::Text(response.to_string().into())).await.is_err() { break; }
                    },
                    outgoing = out_rx.recv() => {
                        let Some(outgoing) = outgoing else { break; };
                        if socket.send(Message::Text(outgoing.to_string().into())).await.is_err() { break; }
                    }
                }
            }
            *bridge.outgoing.lock().await = None;
            for (_, waiter) in bridge.pending.lock().await.drain() { let _ = waiter.send(json!({"ok":false,"error":{"message":"DISCONNECTED"}})); }
        });
    }
    if let Err(error) = daemon.unregister(&service_name) { eprintln!("mDNS unregister failed: {error}"); }
    if let Err(error) = daemon.shutdown() { eprintln!("mDNS shutdown failed: {error}"); }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> std::io::Result<()> {
    process::serve_rpc(|init, host| {
        let data_dir = std::env::current_dir().map_err(|error| format!("Не удалось получить каталог данных: {error}"))?;
        let device_id = persisted_id(&data_dir)?;
        let name = init.info["name"].as_str().filter(|name| !name.trim().is_empty()).map(str::to_owned).unwrap_or_else(|| format!("YaJarvis {}", &device_id[..8]));
        let model = init.info["model"].as_str().filter(|model| !model.trim().is_empty()).unwrap_or_default().to_owned();
        let rpc = Arc::new(RpcState { outgoing: Mutex::new(None), pending: Mutex::new(HashMap::new()), counter: AtomicU64::new(1), slots: Semaphore::new(8) });
        let (stop, stop_rx) = watch::channel(false);
        tokio::spawn(run_listener(device_id.clone(), name, model, host, rpc.clone(), stop_rx));
        Ok(Box::new(HomeAssistantPlugin { device_id, rpc, stop }))
    }).await
}
