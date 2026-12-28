use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::ffi::c_void;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, SocketAddrV4, TcpStream};
use std::os::windows::{ffi::OsStrExt, io::AsRawSocket};
use std::path::{Path, PathBuf};
use std::ptr::NonNull;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

pub const MAX_BODY: usize = 1_048_576;

unsafe extern "C" {
    fn gate_tls_open(socket: usize, pin: *const u8, error: *mut i32) -> *mut c_void;
    fn gate_tls_free(tls: *mut c_void);
    fn gate_tls_has_pending(context: *mut c_void) -> i32;
    fn gate_tls_read(tls: *mut c_void, buffer: *mut u8, capacity: usize) -> i32;
    fn gate_tls_write(tls: *mut c_void, buffer: *const u8, size: usize) -> i32;
    fn gate_private_directory(path: *const u16, volume: *mut u64, id: *mut u8) -> i32;
    fn gate_private_read(path: *const u16, buffer: *mut u8, capacity: u32) -> i32;
    fn gate_live_process(pid: u32, started: f64) -> i32;
}

#[derive(Debug, Serialize)]
pub struct Fault {
    pub status: Option<u16>,
    pub rpc: Option<i64>,
    pub code: &'static str,
    pub phase: String,
    pub retryable: bool,
    pub request_id: Option<String>,
    pub reason: Option<String>,
    pub differences: Vec<Value>,
}

impl Fault {
    pub fn local(code: &'static str, phase: &str, reason: &str) -> Self {
        Self { status: None, rpc: None, code, phase: phase.into(), retryable: false,
               request_id: None, reason: Some(reason.into()), differences: Vec::new() }
    }
}

fn invalid(reason: &str) -> Fault { Fault::local("InvalidServiceReply", "transport", reason) }
fn io_fault(_: io::Error) -> Fault { Fault::local("LinkLost", "transport", "L2 connection interrupted") }

#[derive(Clone)]
pub struct Workspace {
    pub root: PathBuf,
    runtime: PathBuf,
    key: String,
    rpc_pool: Arc<Mutex<RpcPool>>,
}

fn wide(path: &Path) -> Vec<u16> {
    path.as_os_str().encode_wide().chain([0]).collect()
}

fn private_identity(path: &Path) -> Result<(u64, u128), Fault> {
    let mut volume = 0;
    let mut id = [0; 16];
    let path = wide(path);
    if unsafe { gate_private_directory(path.as_ptr(), &mut volume, id.as_mut_ptr()) } == 0 {
        return Err(Fault::local("DiscoveryRejected", "discovery", "Directory identity or private ACL rejected"));
    }
    Ok((volume, u128::from_le_bytes(id)))
}

fn private_read(path: &Path) -> Result<Vec<u8>, Fault> {
    let path = wide(path);
    let mut buffer = vec![0u8; 4096];
    let n = unsafe { gate_private_read(path.as_ptr(), buffer.as_mut_ptr(), buffer.len() as u32) };
    if n <= 0 {
        return Err(Fault::local("DiscoveryUnavailable", "discovery", "Private ticket or discovery unavailable"));
    }
    buffer.truncate(n as usize);
    Ok(buffer)
}

impl Workspace {
    pub fn discover(root: PathBuf) -> Result<Self, Fault> {
        let base = std::env::var_os("LOCALAPPDATA")
            .ok_or_else(|| invalid("Local profile unavailable"))?;
        let runtime = PathBuf::from(base).join("PyTeCK-L2");
        let parent = runtime.join("workspaces");
        let canonical = parent.canonicalize().map_err(|_| invalid("Private workspace parent unavailable"))?;
        if root.parent().and_then(|p| p.canonicalize().ok()).as_ref() != Some(&canonical) {
            return Err(Fault::local("Forbidden", "discovery", "Workspace must be a direct private child"));
        }
        private_identity(&runtime)?;
        private_identity(&parent)?;
        let (volume, id) = private_identity(&root)?;
        let key = hex::encode(Sha256::digest(format!("{volume}:{id}")));
        Ok(Self { root, runtime, key, rpc_pool: Arc::default() })
    }
    pub fn solver_preference(&self) -> Result<PathBuf, Fault> {
        private_identity(&self.runtime)?;
        Ok(self.runtime.join("workbench-chemkin-cli.json"))
    }

    pub fn resource_ref(&self, path: &Path) -> Result<String, Fault> {
        let base = self.root.canonicalize().map_err(|_| invalid("Workspace is unavailable"))?;
        let target = path.canonicalize().map_err(|_| invalid("Selected resource unavailable"))?;
        let relative = target.strip_prefix(base).map_err(|_| {
            Fault::local("Forbidden", "resource", "Use a result under this workspace's controlled exchange")
        })?;
        relative.to_str().filter(|s| !s.is_empty()).map(|s| s.replace('\\', "/"))
            .ok_or_else(|| invalid("Invalid resource reference"))
    }
    pub fn connection(&self) -> Result<Connection, Fault> {
        let directory = self.runtime.join("discovery");
        private_identity(&directory)?;
        let identity: Discovery = serde_json::from_slice(&private_read(&directory.join(format!("{}.json", self.key)))?)
            .map_err(|_| invalid("Malformed discovery file"))?;
        if identity.protocol != 1 || identity.port == 0 || identity.pid == 0 ||
            !valid_hex(&identity.workspace_id, 32) || !valid_hex(&identity.instance_id, 32) ||
            !valid_hex(&identity.cert_pin, 64) || !identity.process_start.is_finite() ||
            unsafe { gate_live_process(identity.pid, identity.process_start) } == 0
        {
            return Err(Fault::local("DiscoveryRejected", "discovery", "Invalid or stale service identity"));
        }
        let secret_root = self.runtime.join("secrets");
        private_identity(&secret_root)?;
        let workspace_secret = secret_root.join(&self.key);
        private_identity(&workspace_secret)?;
        let instance_secret = workspace_secret.join(&identity.instance_id);
        private_identity(&instance_secret)?;
        let mut bytes = private_read(&instance_secret.join("ticket.json"))?;
        let ticket = serde_json::from_slice::<Ticket>(&bytes).map_err(|_| invalid("Malformed private ticket"));
        bytes.fill(0);
        let ticket = ticket?;
        if ticket.token.len() != 64 || !ticket.token.bytes().all(|b| b.is_ascii_alphanumeric() || b'-' == b || b'_' == b) {
            return Err(invalid("Malformed private ticket"));
        }
        let binding = Binding::from(&identity);
        {
            let mut pool = self.rpc_pool.lock().expect("RPC pool");
            if pool.binding.as_ref() != Some(&binding) {
                pool.idle = None;
                pool.binding = Some(binding.clone());
            }
        }
        Ok(Connection { identity, ticket, binding, rpc_pool: self.rpc_pool.clone() })
    }
}

fn valid_hex(s: &str, size: usize) -> bool {
    s.len() == size && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
pub fn valid_id(s: &str) -> bool {
    !s.is_empty() && s.len() <= 128 && s.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Discovery {
    protocol: u8,
    pub workspace_id: String,
    pub instance_id: String,
    pub port: u16,
    pid: u32,
    process_start: f64,
    cert_pin: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Ticket { token: String }

impl Drop for Ticket {
    fn drop(&mut self) {
        unsafe { self.token.as_bytes_mut().fill(0) };
    }
}

struct Tls {
    state: NonNull<c_void>,
    _socket: TcpStream,
}

// The SSPI context has a single owner. Idle transfer is under a mutex and
// no context handle is used by two threads at once.
unsafe impl Send for Tls {}

impl Drop for Tls {
    fn drop(&mut self) { unsafe { gate_tls_free(self.state.as_ptr()) }; }
}

impl Read for Tls {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        if bytes.is_empty() { return Ok(0) }
        let size = unsafe { gate_tls_read(self.state.as_ptr(), bytes.as_mut_ptr(), bytes.len()) };
        usize::try_from(size).map_err(|_| io::Error::other("TLS read failed"))
    }
}

impl Write for Tls {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if bytes.is_empty() { return Ok(0) }
        let size = unsafe { gate_tls_write(self.state.as_ptr(), bytes.as_ptr(), bytes.len()) };
        usize::try_from(size).map_err(|_| io::Error::other("TLS write failed"))
    }
    fn flush(&mut self) -> io::Result<()> { Ok(()) }
}

#[derive(Default, Serialize)]
pub struct Identities {
    pub project_id: Option<String>,
    pub simulation_id: Option<String>,
    pub plan_id: Option<String>,
    pub config_digest: Option<String>,
    pub expected_revision: Option<Value>,
    pub run_id: Option<String>,
    pub attempt_id: Option<String>,
}

#[derive(Clone, PartialEq, Eq)]
struct Binding {
    instance: String,
    workspace: String,
    pin: String,
    port: u16,
    pid: u32,
    process_start: u64,
}
impl From<&Discovery> for Binding {
    fn from(d: &Discovery) -> Self {
        Self { instance:d.instance_id.clone(), workspace:d.workspace_id.clone(),
               pin:d.cert_pin.clone(), port:d.port, pid:d.pid, process_start:d.process_start.to_bits() }
    }
}

struct IdleRpc { socket: BufReader<Tls>, expires: Instant, requests: u8 }
#[derive(Default)]
struct RpcPool { binding: Option<Binding>, idle: Option<IdleRpc> }

pub struct Connection {
    pub identity: Discovery,
    ticket: Ticket,
    binding: Binding,
    rpc_pool: Arc<Mutex<RpcPool>>,
}
pub struct Stream(BufReader<Tls>);

pub fn bounded_line(reader: &mut impl BufRead, limit: usize) -> Result<Option<String>, Fault> {
    let mut bytes = Vec::new();
    let count = reader.take((limit + 1) as u64).read_until(b'\n', &mut bytes).map_err(io_fault)?;
    if count == 0 { return Ok(None) }
    if count > limit || bytes.pop() != Some(b'\n') { return Err(invalid("Line too large or truncated")) }
    if bytes.last() == Some(&b'\r') { bytes.pop(); }
    String::from_utf8(bytes).map(Some).map_err(|_| invalid("Invalid header or event encoding"))
}

struct Response { status: u16, content: String, length: Option<usize>, reusable: bool, reader: BufReader<Tls> }
impl Response {
    fn json(&mut self) -> Result<Value, Fault> {
        if self.content != "application/json" { return Err(invalid("Unexpected JSON content type")) }
        let length = self.length.filter(|l| (1..=MAX_BODY).contains(l))
            .ok_or_else(|| invalid("Invalid Content-Length"))?;
        let mut bytes = vec![0; length];
        self.reader.read_exact(&mut bytes).map_err(io_fault)?;
        strict_json(&bytes)
    }
}

impl Connection {
    pub fn rpc(&self, method: &'static str, ids: Identities, key: Option<String>, payload: Value) -> Result<Value, Fault> {
        for value in [&ids.project_id, &ids.simulation_id, &ids.plan_id, &ids.config_digest, &ids.run_id, &ids.attempt_id, &key].into_iter().flatten() {
            if !valid_id(value) { return Err(Fault::local("InvalidRequest", "host", "Invalid request identity")) }
        }
        let req_id = uuid::Uuid::new_v4().simple().to_string();
        let mut params = serde_json::to_value(ids).expect("fixed identity fields");
        params["protocol_version"] = json!(1);
        params["workspace_id"] = json!(self.identity.workspace_id);
        params["instance_id"] = json!(self.identity.instance_id);
        params["request_id"] = json!(req_id);
        params["idempotency_key"] = json!(key);
        params["payload"] = payload;
        let body = serde_json::to_vec(&json!({"jsonrpc":"2.0", "method":method, "id":req_id, "params":params})).map_err(|_| invalid("Could not encode RPC request"))?;
        if body.len() > MAX_BODY { return Err(Fault::local("PayloadTooLarge", "host", "RPC request exceeds limit")) }
        let idle = self.take_idle();
        let reused = idle.is_some();
        let reply = self.rpc_exchange(&body, &req_id, idle);
        if reused && key.is_none() && reply.as_ref().is_err_and(|e| e.code == "LinkLost") {
            // One idempotent read may be retried on an expired idle socket.
            let refreshed = self.binding.clone();
            if self.rpc_pool.lock().expect("RPC pool").binding.as_ref() == Some(&refreshed) {
                return self.rpc_exchange(&body, &req_id, None);
            }
        }
        reply
    }

    fn take_idle(&self) -> Option<IdleRpc> {
        let mut pool = self.rpc_pool.lock().expect("RPC pool");
        if pool.binding.as_ref() != Some(&self.binding) { return None; }
        pool.idle.take().filter(|idle| idle.expires > Instant::now() && idle.requests < 63)
    }

    fn rpc_exchange(&self, body: &[u8], req_id: &str, idle: Option<IdleRpc>) -> Result<Value, Fault> {
        let previous = idle.as_ref().map_or(0, |value| value.requests);
        let mut response = self.send("POST", "/v1/rpc", Some(body), None, idle.map(|entry|entry.socket))?;
        let value = response.json()?;
        if value["jsonrpc"] != "2.0" || !value.is_object() || value.as_object().unwrap().len() != 3 {
            return Err(invalid("Invalid RPC response envelope"));
        }
        let verified = if response.status == 200 {
            if value["id"] != req_id { return Err(invalid("RPC response doesn't match its request")); }
            Ok(value.get("result").cloned().ok_or_else(|| invalid("No result in successful response"))?)
        } else {
            if value.get("id").is_none() || !(value["id"] == req_id || value["id"].is_null()) {
                return Err(invalid("RPC error doesn't match request"));
            }
            Err(rpc_fault(response.status, &value, Some(req_id.to_owned()))?)
        };
        let mut pool = self.rpc_pool.lock().expect("RPC pool");
        if pool.binding.as_ref() == Some(&self.binding) {
            if matches!(response.status, 400 | 401 | 403) {
                pool.idle = None;
            } else if response.reusable && matches!(response.status, 200 | 404 | 409 | 422 | 423)
                && previous < 62 && response.reader.buffer().is_empty()
                && unsafe { gate_tls_has_pending(response.reader.get_ref().state.as_ptr()) } == 0
            {
                pool.idle = Some(IdleRpc { socket: response.reader,
                    expires: Instant::now() + Duration::from_millis(1600), requests: previous + 1 });
            }
        }
        verified
    }

    pub fn events(&self, cursor: u64) -> Result<Stream, Fault> {
        let mut response = self.send("GET", "/v1/events", None, Some(cursor), None)?;
        if response.status != 200 {
            let value = response.json()?;
            return rpc_fault(response.status, &value, None).and_then(Err);
        }
        if response.content != "text/event-stream" || response.length.is_some() {
            return Err(invalid("Unexpected SSE response"));
        }
        Ok(Stream(response.reader))
    }

    fn open(&self) -> Result<BufReader<Tls>, Fault> {
        let address = SocketAddrV4::new(Ipv4Addr::LOCALHOST, self.identity.port);
        let pin = hex::decode(&self.identity.cert_pin).map_err(|_| invalid("Invalid certificate pin"))?;
        let socket = TcpStream::connect_timeout(&address.into(), Duration::from_secs(5)).map_err(io_fault)?;
        socket.set_nodelay(true).map_err(io_fault)?;
        socket.set_read_timeout(Some(Duration::from_secs(8))).map_err(io_fault)?;
        socket.set_write_timeout(Some(Duration::from_secs(5))).map_err(io_fault)?;
        let mut status = 0;
        let context = unsafe { gate_tls_open(socket.as_raw_socket() as usize, pin.as_ptr(), &mut status) };
        let state = NonNull::new(context).ok_or_else(|| {
            let code = if status as u32 == 0x8009_0322 { "CertificateRejected" } else { "TlsHandshakeFailed" };
            Fault::local(code, "transport", &format!("Schannel status {:08x}", status as u32))
        })?;
        Ok(BufReader::new(Tls { state, _socket: socket }))
    }

    fn send(&self, verb: &str, path: &str, body: Option<&[u8]>, cursor: Option<u64>,
            idle: Option<BufReader<Tls>>) -> Result<Response, Fault> {
        let mut reader = match idle { Some(existing) => existing, None => self.open()? };
        let address = SocketAddrV4::new(Ipv4Addr::LOCALHOST, self.identity.port);
        let mode = if body.is_some() { "keep-alive" } else { "close" };
        let mut headers = format!("{verb} {path} HTTP/1.1\r\nHost: {address}\r\nConnection: {mode}\r\nX-Workspace-ID: {}\r\nX-Instance-ID: {}\r\n",
                               self.identity.workspace_id, self.identity.instance_id);
        if let Some(body) = body {
            headers.push_str(&format!("Content-Type: application/json\r\nContent-Length: {}\r\n", body.len()));
        }
        if let Some(cursor) = cursor {
            headers.push_str(&format!("Last-Event-ID: {cursor}\r\n"));
        }
        let tls = reader.get_mut();
        let mut wire = headers.into_bytes();
        wire.extend_from_slice(b"Authorization: Bearer ");
        let secret = wire.len();
        wire.extend_from_slice(self.ticket.token.as_bytes());
        let secret_end = wire.len();
        wire.extend_from_slice(b"\r\n\r\n");
        if let Some(bytes) = body { wire.extend_from_slice(bytes); }
        let sent = tls.write_all(&wire).map_err(io_fault);
        wire[secret..secret_end].fill(0);
        sent?;

        let line = bounded_line(&mut reader, 1024)?.ok_or_else(|| io_fault(io::ErrorKind::UnexpectedEof.into()))?;
        let (version, status) = line.split_once(' ').ok_or_else(|| invalid("Malformed HTTP status"))?;
        if !matches!(version, "HTTP/1.0" | "HTTP/1.1") {
            return Err(invalid("Unexpected HTTP version"));
        }
        let status: u16 = status.split_whitespace().next().and_then(|x| x.parse().ok()).ok_or_else(|| invalid("Malformed HTTP status"))?;
        if !(200..=599).contains(&status) || (300..400).contains(&status) {
            return Err(Fault::local("RedirectRejected", "transport", "Unexpected HTTP status"));
        }
        let mut content = None;
        let mut length = None;
        let mut connection = None;
        for _ in 0..32 {
            let line = bounded_line(&mut reader, 2048)?.ok_or_else(|| invalid("Truncated HTTP header"))?;
            if line.is_empty() {
                return Ok(Response { status, content: content.ok_or_else(|| invalid("Content-Type missing"))?, length,
                    reusable: version == "HTTP/1.1" && connection.as_deref() == Some("keep-alive"), reader });
            }
            let (k, v) = line.split_once(':').ok_or_else(|| invalid("Malformed HTTP header"))?;
            match k.to_ascii_lowercase().as_str() {
                "content-type" if content.is_none() => content = Some(v.trim().to_owned()),
                "content-length" if length.is_none() => {
                    length = Some(v.trim().parse().map_err(|_| invalid("Malformed Content-Length"))?);
                }
                "connection" if connection.is_none() => connection = Some(v.trim().to_ascii_lowercase()),
                "connection" | "content-type" | "content-length" | "transfer-encoding" => return Err(invalid("Unsupported HTTP header")),
                _ => ()
            }
        }
        Err(invalid("Too many HTTP headers"))
    }
}

pub enum StreamItem { Heartbeat, Reset, Event(u64, Value) }
impl Stream {
    pub fn next(&mut self) -> Result<StreamItem, Fault> {
        let mut name: Option<String> = None;
        let mut id = None;
        let mut data = None;
        for _ in 0..4 {
            let line = bounded_line(&mut self.0, MAX_BODY)?.ok_or_else(|| invalid("SSE ended without an event"))?;
            if line.is_empty() {
                return match (name.as_deref(), id, data) {
                    (Some("workspace"), Some(seq), Some(value)) => Ok(StreamItem::Event(seq, value)),
                    (Some("snapshot-required"), None, Some(Value::Object(_))) => Ok(StreamItem::Reset),
                    (Some("heartbeat"), None, None) => Ok(StreamItem::Heartbeat),
                    _ => Err(invalid("Malformed SSE frame")),
                };
            }
            if line == ": heartbeat" && name.is_none() { name = Some("heartbeat".into()); continue; }
            match line.split_once(": ") {
                Some(("event", value)) if name.is_none() => name = Some(value.into()),
                Some(("id", value)) if id.is_none() => id = Some(value.parse().map_err(|_| invalid("Malformed SSE cursor"))?),
                Some(("data", value)) if data.is_none() => data = Some(strict_json(value.as_bytes())?),
                _ => return Err(invalid("Unsupported SSE line")),
            }
        }
        Err(invalid("Oversize SSE frame"))
    }
}

struct Strict(Value);

impl<'de> Deserialize<'de> for Strict {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        use serde::de::{self, MapAccess, SeqAccess, Visitor};
        struct JsonVisitor;
        impl<'de> Visitor<'de> for JsonVisitor {
            type Value = Strict;
            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result { f.write_str("JSON without duplicate keys") }
            fn visit_bool<E: de::Error>(self, v: bool) -> Result<Strict,E> { Ok(Strict(json!(v))) }
            fn visit_i64<E: de::Error>(self, v: i64) -> Result<Strict,E> { Ok(Strict(json!(v))) }
            fn visit_u64<E: de::Error>(self, v: u64) -> Result<Strict,E> { Ok(Strict(json!(v))) }
            fn visit_f64<E: de::Error>(self, v: f64) -> Result<Strict,E> {
                serde_json::Number::from_f64(v).map(|n| Strict(Value::Number(n)))
                    .ok_or_else(|| E::custom("nonfinite JSON number"))
            }
            fn visit_str<E: de::Error>(self, v: &str) -> Result<Strict,E> { Ok(Strict(json!(v))) }
            fn visit_string<E: de::Error>(self, v: String) -> Result<Strict,E> { Ok(Strict(Value::String(v))) }
            fn visit_unit<E: de::Error>(self) -> Result<Strict,E> { Ok(Strict(Value::Null)) }
            fn visit_seq<A: SeqAccess<'de>>(self, mut a: A) -> Result<Strict,A::Error> {
                let mut values = Vec::new();
                while let Some(Strict(value)) = a.next_element()? { values.push(value); }
                Ok(Strict(Value::Array(values)))
            }
            fn visit_map<A: MapAccess<'de>>(self, mut a: A) -> Result<Strict,A::Error> {
                let mut entries = serde_json::Map::new();
                while let Some((key,Strict(value))) = a.next_entry()? {
                    if entries.insert(key,value).is_some() { return Err(de::Error::custom("duplicate JSON key")); }
                }
                Ok(Strict(Value::Object(entries)))
            }
        }
        d.deserialize_any(JsonVisitor)
    }
}

fn strict_json(bytes: &[u8]) -> Result<Value, Fault> {
    serde_json::from_slice::<Strict>(bytes).map(|json| json.0).map_err(|_| invalid("Malformed or duplicated JSON response"))
}

fn rpc_fault(status: u16, value: &Value, request_id: Option<String>) -> Result<Fault, Fault> {
    let error = value.get("error").ok_or_else(|| invalid("RPC error missing"))?;
    let data = error.get("data").ok_or_else(|| invalid("RPC error data missing"))?;
    let code = match (status, error["code"].as_i64(), data["code"].as_str()) {
        (400, Some(-32600), Some("InvalidRequest")) => "InvalidRequest",
        (400, Some(-32700), Some("ParseError")) => "ParseError",
        (401, Some(-32001), Some("Unauthorized")) => "Unauthorized",
        (403, Some(-32003), Some("Forbidden")) => "Forbidden",
        (404, Some(-32601), Some("MethodNotFound")) => "MethodNotFound",
        (409, Some(-32010), Some("PlanStale")) => "PlanStale",
        (409, Some(-32011), Some("RevisionConflict")) => "RevisionConflict",
        (409, Some(-32012), Some("IdempotencyConflict")) => "IdempotencyConflict",
        (409, Some(-32013), Some("AttemptStale")) => "AttemptStale",
        (409, Some(-32014), Some("SnapshotRequired")) => "SnapshotRequired",
        (413, Some(-32041), Some("PayloadTooLarge")) => "PayloadTooLarge",
        (422, Some(-32042), Some("InvalidValue")) => "InvalidValue",
        (422, Some(-32043), Some("SelectorMismatch")) => "SelectorMismatch",
        (422, Some(-32044), Some("NotAvailable")) => "NotAvailable",
        (423, Some(-32023), Some("WorkspaceLocked")) => "WorkspaceLocked",
        (423, Some(-32024), Some("WorkspaceActive")) => "WorkspaceActive",
        (423, Some(-32025), Some("LegacyWriteDisabled")) => "LegacyWriteDisabled",
        (429, Some(-32029), Some("Busy")) => "Busy",
        (500, Some(-32603), Some("InternalError")) => "InternalError",
        (503, Some(-32053), Some("ServiceUnavailable")) => "ServiceUnavailable",
        _ => return Err(invalid("Unrecognized HTTP/RPC error pairing")),
    };
    if error["message"] != code { return Err(invalid("Mismatched RPC error code")) }
    Ok(Fault {
        status: Some(status), rpc: error["code"].as_i64(), code, request_id,
        phase: data["phase"].as_str().unwrap_or("service").to_owned(), retryable: data["retryable"] == true,
        reason: data["reason"].as_str().or_else(|| data["message"].as_str()).map(str::to_owned),
        differences: data["differences"].as_array().cloned().unwrap_or_default(),
    })
}
