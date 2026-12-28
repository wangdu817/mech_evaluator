#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod transport;
mod native;
mod business;
mod projects;
mod resources;

mod solver;
use solver::{solver_settings, solver_bind, solver_doctor, solver_preview};
use business::{choose_resource, scope_summary, grid_settings, grid_preview, apply_draft, check_plan, plan_page, start_run, cancel_attempt, skip_task,
               save_project, open_result, result_slice, score_result, redraw_result, compare_results};

use projects::{open_project, create_project, create_simulation, configure_draft, preview_archive, save_as_project, export_project, save_settings};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, atomic::{AtomicBool, AtomicU64, Ordering}};
use tauri::{Emitter, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use transport::{Fault, Identities, StreamItem, Workspace};
use uuid::Uuid;

fn local_fault(code: &'static str, reason: &str) -> Fault { Fault::local(code, "host", reason) }

#[derive(Clone)]
struct Session {
    id: String, workspace_id: String, instance_id: String, workspace: Workspace,
    fence: Arc<AtomicU64>, trusted: Arc<Mutex<Option<u64>>>,
}
impl Session {
    fn connection(&self) -> Result<transport::Connection, Fault> {
        let connection = self.workspace.connection()?;
        if connection.identity.workspace_id != self.workspace_id || connection.identity.instance_id != self.instance_id {
            return Err(local_fault("SnapshotRequired", "Workspace instance changed"));
        }
        Ok(connection)
    }
}

struct Subscription { id: String, stop: AtomicBool, live: AtomicBool, last: AtomicU64, ack: AtomicU64 }
#[derive(Default)]
struct SessionState { connection: Option<Session>, stream: Option<Arc<Subscription>> }
struct Host {
    root: Option<PathBuf>,
    session: Mutex<SessionState>,
    resources: Mutex<std::collections::HashMap<String, business::Resource>>,
    theme_epoch: Arc<AtomicU64>,
}

impl Host {
    fn session(&self, window: &WebviewWindow, id: &str) -> Result<Session, Fault> {
        authorize(window)?;
        let state = self.session.lock().expect("host mutex");
        state.connection.as_ref().filter(|s| s.id == id).cloned()
            .ok_or_else(|| local_fault("Forbidden", "Unknown or expired window session"))
    }
}

fn is_local(url: &tauri::Url) -> bool {
    (url.scheme() == "http" && url.host_str() == Some("tauri.localhost") ||
     url.scheme() == "tauri" && url.host_str() == Some("localhost")) &&
        url.port().is_none() && url.username().is_empty() && url.password().is_none() &&
        matches!(url.path(), "/" | "/index.html") && url.query().is_none()
}

fn authorize(window: &WebviewWindow) -> Result<(), Fault> {
    if window.label() == "main" && window.url().as_ref().is_ok_and(is_local) { return Ok(()) }
    Err(local_fault("Forbidden", "Unexpected IPC origin"))
}

async fn blocking<T: Send + 'static>(job: impl FnOnce() -> Result<T, Fault> + Send + 'static) -> Result<T, Fault> {
    tauri::async_runtime::spawn_blocking(job).await.map_err(|_| local_fault("HostError", "Host task aborted"))?
}

fn snapshot(session: &Session) -> Result<Value, Fault> {
    let mut reply = session.connection()?.rpc("workspace.snapshot", Identities::default(), None, json!({}))?;
    if reply["workspace_id"] != session.workspace_id || reply["state"]["schema_version"] != 1 {
        return Err(local_fault("InvalidServiceReply", "Snapshot identity or schema differs"));
    }
    let seq = reply["last_event_seq"].as_u64().ok_or_else(|| local_fault("InvalidServiceReply", "Snapshot watermark invalid"))?;
    session.fence.fetch_max(seq, Ordering::AcqRel);
    reply["last_event_seq"] = json!(seq.to_string());
    Ok(reply)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FrameInput { epoch: String, ready: bool }

#[tauri::command]
fn frame_ready(window: WebviewWindow, host: State<'_, Host>, input: FrameInput) -> Result<(), Fault> {
    authorize(&window)?;
    if !input.ready || input.epoch.parse::<u64>().ok() != Some(host.theme_epoch.load(Ordering::Acquire)) { return Err(local_fault("InvalidRequest", "Invalid first-frame receipt")) }
    let look = native::Appearance::current();
    let _ = window.set_background_color(Some(look.color(look.mica)));
    window.show().map_err(|_| local_fault("HostError", "Could not show window"))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ConnectInput { resource: Option<String> }

#[tauri::command]
async fn connect_workspace(window: WebviewWindow, host: State<'_, Host>, input: ConnectInput) -> Result<Value, Fault> {
    authorize(&window)?;
    let root = if let Some(handle) = input.resource {
        host.resources.lock().expect("resources").remove(&handle)
            .ok_or_else(|| local_fault("Forbidden", "Unknown workspace selection"))?.workspace()?
    } else {
        let state = host.session.lock().expect("session");
        state.connection.as_ref().map(|s| s.workspace.root.clone()).or_else(|| host.root.clone())
            .ok_or_else(|| local_fault("WorkspaceUnavailable", "请选择已准备的工作区"))?
    };
    let previous = host.session.lock().expect("host mutex").connection.clone();
    let (session, view) = blocking(move || {
        let workspace = Workspace::discover(root)?;
        let connection = workspace.connection()?;
        let trusted = previous.as_ref().filter(|old| old.workspace_id == connection.identity.workspace_id &&
                old.workspace.root == workspace.root).map_or_else(|| Arc::new(Mutex::new(None)), |old| old.trusted.clone());
        let session = Session { id: Uuid::new_v4().simple().to_string(), workspace_id: connection.identity.workspace_id,
                                instance_id: connection.identity.instance_id, workspace,
                                fence: Arc::new(AtomicU64::new(0)), trusted };
        let view = snapshot(&session)?;
        Ok((session, view))
    }).await?;
    let trusted = *session.trusted.lock().expect("trusted watermark");
    let payload = json!({"session":session.id, "workspace_id":session.workspace_id, "snapshot":view,
                         "trusted_ack":trusted.map(|seq| seq.to_string())});
    let mut state = host.session.lock().expect("host mutex");
    if let Some(old) = state.stream.take() { old.stop.store(true, Ordering::Release); }
    state.connection = Some(session);
    Ok(payload)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SessionInput { session: String }

#[tauri::command]
async fn workspace_snapshot(window: WebviewWindow, host: State<'_, Host>, input: SessionInput) -> Result<Value, Fault> {
    let session = host.session(&window, &input.session)?;
    blocking(move || snapshot(&session)).await
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SelectionBinding {
    edit_seq: i64,
    draft_ref: Option<String>,
    scope_version: Option<String>,
    project_revision: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SelectionInput {
    session: String,
    project_id: Option<String>,
    simulation_id: String,
    binding: Option<SelectionBinding>,
    cursor: Option<String>,
    mechanism_cursor: Option<String>,
    limit: Option<u16>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct RowRef { input_id: String, sha256: String, group_id: String, point_index: u64 }

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SelectionPage {
    project_id: Option<String>,
    simulation_id: String,
    edit_seq: i64,
    draft_ref: Option<String>,
    scope_version: Option<String>,
    project_revision: Option<String>,
    selection_state: String,
    selection_known: bool,
    rows: Vec<RowRef>,
    offset: usize,
    limit: usize,
    total: usize,
    has_more: bool,
    next_cursor: Option<String>,
    mechanisms: Vec<String>,
    mechanism_offset: usize,
    mechanism_total: usize,
    mechanism_has_more: bool,
    mechanism_next_cursor: Option<String>,
}

#[tauri::command]
async fn draft_selection_page(window: WebviewWindow, host: State<'_, Host>, input: SelectionInput) -> Result<SelectionPage, Fault> {
    let session = host.session(&window, &input.session)?;
    let limit = input.limit.unwrap_or(256);
    if !(1..=256).contains(&limit) || (input.cursor.is_some() || input.mechanism_cursor.is_some()) && input.binding.is_none() {
        return Err(local_fault("InvalidRequest", "Invalid selection page bounds or binding"));
    }
    if [&input.cursor, &input.mechanism_cursor].into_iter().flatten().any(|c| !transport::valid_id(c)) {
        return Err(local_fault("InvalidRequest", "Invalid selection cursor"));
    }
    blocking(move || {
        let ids = Identities { project_id: input.project_id.clone(), simulation_id: Some(input.simulation_id.clone()), ..Default::default() };
        let mut payload = json!({"cursor":input.cursor, "mechanism_cursor":input.mechanism_cursor, "limit":limit});
        if let Some(binding) = input.binding {
            payload["edit_seq"] = json!(binding.edit_seq);
            payload["draft_ref"] = json!(binding.draft_ref);
            payload["scope_version"] = json!(binding.scope_version);
            payload["project_revision"] = json!(binding.project_revision);
        }
        let value = session.connection()?.rpc("draft.selection.page", ids, None, payload)?;
        let page: SelectionPage = serde_json::from_value(value)
            .map_err(|_| local_fault("InvalidServiceReply", "Selection page violates its schema"))?;
        if page.project_id != input.project_id || page.simulation_id != input.simulation_id ||
            page.rows.len() > usize::from(limit) || page.mechanisms.len() > usize::from(limit) ||
            page.limit != usize::from(limit) ||
            page.has_more != page.next_cursor.is_some() || page.mechanism_has_more != page.mechanism_next_cursor.is_some() ||
            page.offset.saturating_add(page.rows.len()) > page.total ||
            page.mechanism_offset.saturating_add(page.mechanisms.len()) > page.mechanism_total ||
            !matches!((page.selection_state.as_str(), page.selection_known), ("known", true) | ("unknown", false)) ||
            (!page.selection_known && (page.total != 0 || page.mechanism_total != 0))
        {
            return Err(local_fault("InvalidServiceReply", "Selection page identity or count differs"));
        }
        Ok(page)
    }).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ScopeInput {
    session: String,
    project_id: Option<String>,
    simulation_id: String,
    parent_id: String,
    scope_version: String,
    cursor: Option<String>,
    limit: Option<u16>,
}

#[tauri::command]
async fn scope_page(window: WebviewWindow, host: State<'_, Host>, input: ScopeInput) -> Result<Value, Fault> {
    let session = host.session(&window, &input.session)?;
    let limit = input.limit.unwrap_or(256);
    if !(1..=256).contains(&limit) || !transport::valid_id(&input.parent_id) ||
        input.cursor.as_ref().is_some_and(|c| !transport::valid_id(c)) ||
        !transport::valid_id(&input.scope_version) {
        return Err(local_fault("InvalidRequest", "Invalid scope page input"));
    }
    blocking(move || {
        let ids = Identities { project_id: input.project_id, simulation_id: Some(input.simulation_id), ..Default::default() };
        let payload = json!({"parent_id":input.parent_id, "scope_version":input.scope_version, "cursor":input.cursor, "limit":limit});
        let result = session.connection()?.rpc("scope.page", ids, None, payload)?;
        if result["scope_version"] != input.scope_version || result["parent_id"] != input.parent_id ||
            !result["items"].as_array().is_some_and(|rows| rows.len() <= usize::from(limit)) {
            return Err(local_fault("InvalidServiceReply", "Scope page identity or count differs"));
        }
        Ok(result)
    }).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct WatchInput { session: String, cursor: Option<String> }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AckInput { session: String, epoch: String, seq: String }

fn parse_cursor(s: &str) -> Result<u64, Fault> {
    if s.is_empty() || s.len() > 19 || !s.bytes().all(|b| b.is_ascii_digit()) {
        return Err(local_fault("InvalidRequest", "Invalid event cursor"));
    }
    s.parse().map_err(|_| local_fault("InvalidRequest", "Invalid event cursor"))
}

fn project_event(mut item: Value, seq: u64, workspace_id: &str) -> Result<Value, Fault> {
    let fail = || local_fault("SnapshotRequired", "Event projection violated bounds");
    if item["seq"].as_u64() != Some(seq) || item["workspace_id"] != workspace_id {
        return Err(fail());
    }
    let fields = item.as_object_mut().ok_or_else(fail)?;
    let limit = |key: &str| match key {
        "reason" => 4096, "log_ref" => 512, _ => 256
    };
    let public = ["workspace_id", "code", "phase", "reason", "log_ref", "task_id",
        "case_id", "attempt_id", "project_id", "simulation_id", "run_id", "plan_id"];
    let mut projected = serde_json::Map::new();
    projected.insert("seq".into(), json!(seq.to_string()));
    for key in public {
        match fields.remove(key) {
            Some(Value::String(text)) if text.len() <= limit(key) => { projected.insert(key.into(), json!(text)); },
            Some(Value::Null) | None if !matches!(key, "workspace_id" | "code" | "phase") => (),
            _ => return Err(fail()),
        }
    }
    match fields.remove("progress") {
        Some(Value::Object(progress)) => {
            let done = progress.get("done").and_then(Value::as_u64).ok_or_else(fail)?;
            let total = progress.get("total").and_then(Value::as_u64).ok_or_else(fail)?;
            if done > total { return Err(fail()); }
            projected.insert("progress".into(), json!({"done":done,"total":total}));
        },
        Some(Value::Null) | None => (),
        _ => return Err(fail()),
    }
    Ok(Value::Object(projected))
}

fn stream_task(window: WebviewWindow, session: Session, control: Arc<Subscription>, cursor: u64) -> Result<(), Fault> {
    let mut stream = session.connection()?.events(cursor)?;
    control.live.store(true, Ordering::Release);
    let mut last = cursor;
    let mut unsettled = std::collections::VecDeque::new();
    let mut bytes = 0;
    let notify = |name, data: Value| {
        if control.stop.load(Ordering::Acquire) { return Ok(()) }
        window.emit_to("main", name, data).map_err(|_| local_fault("HostError", "Could not deliver event"))
    };
    notify("l2-link", json!({"workspace_id":session.workspace_id,"epoch":control.id,"state":"streaming","fault":null}))?;
    while !control.stop.load(Ordering::Acquire) {
        while unsettled.front().is_some_and(|(seq, _)| *seq <= control.ack.load(Ordering::Acquire)) {
            if let Some((_, count)) = unsettled.pop_front() { bytes -= count; }
        }
        match stream.next()? {
            StreamItem::Heartbeat => (),
            StreamItem::Reset => return Err(local_fault("SnapshotRequired", "L2 requests a fresh snapshot")),
            StreamItem::Event(seq, item) => {
                if seq <= last { continue; }
                if last.checked_add(1) != Some(seq) {
                    return Err(local_fault("SnapshotRequired", "Event watermark gap"));
                }
                let item = project_event(item, seq, &session.workspace_id)?;
                let size = item.to_string().len();
                if unsettled.len() >= 512 || bytes + size > 2 * 1024 * 1024 {
                    return Err(local_fault("SnapshotRequired", "Event buffer overflow"));
                }
                last = seq;
                unsettled.push_back((seq, size));
                bytes += size;
                control.last.store(seq, Ordering::Release);
                notify("l2-workspace", json!({"workspace_id":session.workspace_id,"epoch":control.id,"item":item}))?;
            }
        }
    }
    Ok(())
}

#[tauri::command]
fn watch_events(window: WebviewWindow, host: State<'_, Host>, input: WatchInput) -> Result<Option<String>, Fault> {
    let session = host.session(&window, &input.session)?;
    let cursor = input.cursor.as_deref().map(parse_cursor).transpose()?;
    let mut state = host.session.lock().expect("host mutex");
    if state.connection.as_ref().is_none_or(|current| current.id != session.id) {
        return Err(local_fault("Forbidden", "Session changed"));
    }
    if let Some(old) = state.stream.take() { old.stop.store(true, Ordering::Release); }
    let Some(cursor) = cursor else { return Ok(None); };
    let trusted = *session.trusted.lock().expect("trusted watermark");
    if cursor != trusted.unwrap_or_else(|| session.fence.load(Ordering::Acquire)) {
        return Err(local_fault("SnapshotRequired", "Cursor must match the host's trusted watermark"));
    }
    let control = Arc::new(Subscription { id: Uuid::new_v4().simple().to_string(), stop: AtomicBool::new(false), live: AtomicBool::new(false),
                                           last: AtomicU64::new(cursor), ack: AtomicU64::new(cursor) });
    let epoch = control.id.clone();
    state.stream = Some(control.clone());
    std::thread::spawn(move || {
        if let Err(error) = stream_task(window.clone(), session.clone(), control.clone(), cursor) {
            if !control.stop.swap(true, Ordering::AcqRel) {
                let name = if error.code == "SnapshotRequired" { "l2-reset" } else { "l2-link" };
                let _ = window.emit_to("main", name, json!({"workspace_id":session.workspace_id, "epoch":control.id,
                    "reason":error.reason,"state":"lost","fault":error}));
            }
        }
    });
    Ok(Some(epoch))
}

#[tauri::command]
fn ack_events(window: WebviewWindow, host: State<'_, Host>, input: AckInput) -> Result<(), Fault> {
    let session = host.session(&window, &input.session)?;
    let ack = parse_cursor(&input.seq)?;
    let state = host.session.lock().expect("host mutex");
    let control = state.stream.as_ref().filter(|s| s.id == input.epoch && !s.stop.load(Ordering::Acquire))
        .ok_or_else(|| local_fault("SnapshotRequired", "Old subscription"))?;
    if ack > control.last.load(Ordering::Acquire) { return Err(local_fault("InvalidRequest", "Acknowledgment ahead of stream")); }
    control.ack.fetch_max(ack, Ordering::AcqRel);
    let mut trusted = session.trusted.lock().expect("trusted watermark");
    *trusted = Some(trusted.map_or(ack, |old| old.max(ack)));
    Ok(())
}

fn main() {
    let root = std::env::var_os("RESPECTH_WORKBENCH_WORKSPACE").map(PathBuf::from);
    let browser_profile = std::env::var_os("RESPECTH_WORKBENCH_WEBVIEW").map(PathBuf::from);
    let theme_epoch = Arc::new(AtomicU64::new(1));
    tauri::Builder::default()
        .manage(Host { root, session: Mutex::default(), resources: Mutex::default(), theme_epoch: theme_epoch.clone() })
        .invoke_handler(tauri::generate_handler![frame_ready, connect_workspace, workspace_snapshot,
            draft_selection_page, scope_page, scope_summary, watch_events, ack_events, choose_resource, grid_settings, grid_preview, apply_draft, check_plan,
            solver_settings, solver_bind, solver_doctor, solver_preview,
            plan_page, start_run, cancel_attempt, skip_task, save_project, open_result, result_slice,
            score_result, redraw_result, compare_results,
            open_project, create_project, create_simulation, configure_draft, preview_archive, save_as_project, export_project, save_settings])
        .setup(move |app| {
            let look = native::Appearance::current();
            let script = format!("window.__RESPECTH_THEME__ = {};", look.data(1, 1.));
            let mut builder = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("ReSpecTh Workbench")
                .inner_size(1260., 820.)
                .min_inner_size(640., 420.)
                .visible(false)
                .decorations(true)
                .theme(Some(look.theme))
                .background_color(look.color(look.mica))
                .transparent(look.mica)
                .initialization_script(script)
                .drag_and_drop(false)
                .on_navigation(is_local)
                .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny);
            #[cfg(debug_assertions)]
            { builder = builder.devtools(false); }
            if let Some(profile) = &browser_profile { builder = builder.data_directory(profile.clone()); }
            if look.mica { builder = builder.effects(tauri::window::EffectsBuilder::new().effect(tauri::window::Effect::Mica).build()); }
            let window = builder.build()?;
            native::install_tray(app, &window)?;
            native::monitor(window, look, theme_epoch);
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("Tauri host failed");
}
