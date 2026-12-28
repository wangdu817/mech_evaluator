use crate::{Fault, Host, Identities, RowRef, State, Value, WebviewWindow, authorize, blocking, json, local_fault, native};
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};
use uuid::Uuid;

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Purpose {
    Workspace, ResultFile, ResultDirectory, Dataset, Mechanism,
    SolverInstallation, SolverReactor, PreviewMechanism, PreviewThermo, PreviewTransport,
}

#[derive(Clone)]
pub struct Resource {
    purpose: Purpose,
    session: Option<String>,
    path: PathBuf,
    expires: Instant,
}
impl Resource {
    pub fn workspace(&self) -> Result<PathBuf, Fault> {
        if self.purpose != Purpose::Workspace || self.expires <= Instant::now() || self.session.is_some() {
            return Err(local_fault("Forbidden", "Workspace selection expired"));
        }
        Ok(self.path.clone())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ChooseInput { purpose: Purpose, session: Option<String> }

#[tauri::command]
pub fn choose_resource(window: WebviewWindow, host: State<'_, Host>, input: ChooseInput) -> Result<Option<Value>, Fault> {
    authorize(&window)?;
    if input.purpose == Purpose::Workspace {
        if input.session.is_some() { return Err(local_fault("InvalidRequest", "Workspace chooser does not take a session")); }
    } else {
        host.session(&window, input.session.as_deref().unwrap_or_default())?;
    }
    let Some(path) = native::choose(&window, match input.purpose {
        Purpose::Workspace | Purpose::ResultDirectory => 1,
        Purpose::ResultFile => 0,
        Purpose::Dataset => 2,
        Purpose::Mechanism => 3,
        Purpose::SolverInstallation => 4,
        Purpose::SolverReactor => 5,
        Purpose::PreviewMechanism => 6,
        Purpose::PreviewThermo | Purpose::PreviewTransport => 7,
    })? else { return Ok(None) };
    let name = path.file_name().and_then(|name| name.to_str()).unwrap_or("已选资源").to_owned();
    let handle = Uuid::new_v4().simple().to_string();
    let resource = Resource { path, purpose: input.purpose, session: input.session, expires: Instant::now() + Duration::from_secs(120) };
    let mut items = host.resources.lock().expect("resources");
    items.retain(|_, item| item.expires > Instant::now());
    if items.len() >= 32 { return Err(local_fault("Busy", "Too many unresolved selections")) }
    items.insert(handle.clone(), resource);
    Ok(Some(json!({"handle":handle,"display_name":name})))
}

pub(crate) fn resource_path(host: &Host, session: &str, handle: &str, purpose: Purpose) -> Result<PathBuf, Fault> {
    host.resources.lock().expect("resources").get(handle)
        .filter(|r| r.expires > Instant::now() && r.purpose == purpose && r.session.as_deref() == Some(session))
        .map(|r| r.path.clone()).ok_or_else(|| local_fault("Forbidden", "Native file selection expired or has the wrong purpose"))
}

pub(crate) fn write_gate(host: &Host, session: &str, intent: &str) -> Result<(), Fault> {
    let state = host.session.lock().expect("host mutex");
    if !crate::transport::valid_id(intent) || state.connection.as_ref().is_none_or(|s| s.id != session) ||
        state.stream.as_ref().is_none_or(|s|
            !s.live.load(Ordering::Acquire) || s.stop.load(Ordering::Acquire) ||
            s.ack.load(Ordering::Acquire) != s.last.load(Ordering::Acquire) ||
            state.connection.as_ref().is_none_or(|c| s.ack.load(Ordering::Acquire) < c.fence.load(Ordering::Acquire)))
    {
        return Err(local_fault("WriteUnavailable", "Waiting for the authenticated stream and rendered watermark"));
    }
    Ok(())
}

pub(crate) async fn call(window: WebviewWindow, host: &Host, session: String, method: &'static str,
              ids: Identities, intent: Option<String>, payload: Value) -> Result<Value, Fault> {
    let current = host.session(&window, &session)?;
    if let Some(key) = &intent { write_gate(host, &session, key)?; }
    blocking(move || current.connection()?.rpc(method, ids, intent, payload)).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SummaryInput {
    session: String, project_id: String, simulation_id: String, scope_version: Option<String>,
    edit_seq: i64, draft_ref: Option<String>, cursor: Option<String>,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
enum SummaryKind { Root, Xml, DataGroup, Physical }

#[derive(Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum SelectionState { Known, Unknown }

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SummaryNode {
    id: String, parent_id: Option<String>, kind: SummaryKind, label: String,
    child_count: u64, total: u64, selected: Option<u64>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Summary {
    project_id: String, simulation_id: String, scope_version: Option<String>,
    edit_seq: i64, draft_ref: Option<String>, nodes: Vec<SummaryNode>, node_count: usize,
    next_cursor: Option<String>, selection_state: SelectionState, first_parent_id: Option<String>,
    viewport_selected_ids: Option<Vec<String>>,
}

#[tauri::command]
pub async fn scope_summary(window: WebviewWindow, host: State<'_, Host>, input: SummaryInput) -> Result<Summary, Fault> {
    let valid_digest = |text: &str| text.len() == 64 && text.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
    if input.edit_seq < -1 || input.scope_version.as_deref().is_some_and(|s| !valid_digest(s)) ||
        input.draft_ref.as_deref().is_some_and(|s| !valid_digest(s)) ||
        input.cursor.as_ref().is_some_and(|s| s.len() > 4096) {
        return Err(local_fault("InvalidRequest", "Scope summary binding invalid"));
    }
    let ids = Identities { project_id: Some(input.project_id.clone()), simulation_id: Some(input.simulation_id.clone()), ..Default::default() };
    let data = call(window, &host, input.session, "scope.summary", ids, None,
        json!({"scope_version":input.scope_version,"edit_seq":input.edit_seq,"draft_ref":input.draft_ref,"cursor":input.cursor})).await?;
    let summary: Summary = serde_json::from_value(data)
        .map_err(|_| local_fault("ProtocolError", "Scope summary projection invalid"))?;
    let known = summary.selection_state == SelectionState::Known;
    let mut node_ids = std::collections::HashSet::new();
    if summary.project_id != input.project_id || summary.simulation_id != input.simulation_id ||
        summary.scope_version != input.scope_version || summary.edit_seq != input.edit_seq || summary.draft_ref != input.draft_ref ||
        summary.nodes.len() > summary.node_count || summary.viewport_selected_ids.is_some() != known ||
        summary.viewport_selected_ids.as_ref().is_some_and(|ids| ids.len() > 32 || ids.iter().any(|id| id.len() > 512) ||
            ids.iter().collect::<std::collections::HashSet<_>>().len() != ids.len()) ||
        summary.nodes.iter().any(|node| !node_ids.insert(&node.id) || node.selected.is_some() != known ||
            node.selected.is_some_and(|selected| selected > node.total) || node.id.len() > 512 ||
            (matches!(node.kind, SummaryKind::Root) != (node.id == "root" && node.parent_id.is_none()))) {
        return Err(local_fault("ProtocolError", "Scope summary identity or counts invalid"));
    }
    Ok(summary)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Simulation { project_id: String, simulation_id: String, expected_revision: u64 }
impl Simulation {
    pub(crate) fn identities(self) -> Identities {
        Identities { project_id: Some(self.project_id), simulation_id: Some(self.simulation_id),
            expected_revision: Some(json!(self.expected_revision)), ..Default::default() }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PlanKey { project_id: String, simulation_id: String, expected_revision: u64, plan_id: String, config_digest: String }
impl PlanKey {
    fn identities(self) -> Identities {
        Identities { plan_id: Some(self.plan_id), config_digest: Some(self.config_digest),
            ..Simulation { project_id:self.project_id, simulation_id:self.simulation_id, expected_revision:self.expected_revision }.identities() }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ApplyInput {
    session: String, intent: String, simulation: Simulation, edit_seq: u64, base_ref: String,
    rows: Vec<RowRef>, mechanism_ids: Vec<String>, grid_change: Option<GridChange>,
    solver_change: Option<crate::solver::SolverChange>,
}

#[tauri::command]
pub async fn apply_draft(window: WebviewWindow, host: State<'_, Host>, input: ApplyInput) -> Result<Value, Fault> {
    if input.rows.len() > 10000 || input.mechanism_ids.len() > 256 ||
        !crate::transport::valid_id(&input.base_ref) ||
        input.mechanism_ids.iter().any(|id| !crate::transport::valid_id(id)) {
        return Err(local_fault("InvalidRequest", "Draft bounds or identifiers invalid"));
    }
    let current = host.session(&window, &input.session)?;
    write_gate(&host, &input.session, &input.intent)?;
    blocking(move || {
        let mut settings = json!({});
        if let Some(change) = input.grid_change { settings["grid_change"] = json!(change); }
        if let Some(change) = input.solver_change { settings["solver_change"] = json!(change); }
        let registered_draft = json!({"base_ref":input.base_ref,"rows":input.rows,
                                    "mechanism_ids":input.mechanism_ids,"settings":settings});
        let serialized = serde_json::to_string(&registered_draft)
            .map_err(|_| local_fault("InvalidRequest", "Could not encode selection"))?;
        let connection = current.connection()?;
        if serialized.len() < crate::transport::MAX_BODY - 4096 {
            return connection.rpc("draft.apply", input.simulation.identities(), Some(input.intent),
                json!({"edit_seq":input.edit_seq,"draft":registered_draft}));
        }
        let mut parts = Vec::new();
        let mut lower = 0;
        while lower < serialized.len() {
            let mut upper = (lower + 124 * 1024).min(serialized.len());
            while !serialized.is_char_boundary(upper) { upper -= 1; }
            parts.push(&serialized[lower..upper]);
            lower = upper;
        }
        if parts.len() > 64 || input.intent.len() > 100 {
            return Err(local_fault("PayloadTooLarge", "Selection exceeds the draft staging budget"));
        }
        let parts_ref = format!("parts.{}", input.intent);
        for (index, chunk) in parts.iter().enumerate() {
            let ids = Identities { project_id: Some(input.simulation.project_id.clone()),
                simulation_id: Some(input.simulation.simulation_id.clone()),
                expected_revision: Some(json!(input.simulation.expected_revision)), ..Default::default() };
            connection.rpc("draft.part", ids, Some(format!("{}.part.{index}", input.intent)),
                json!({"edit_seq": input.edit_seq, "parts_ref": parts_ref, "index":index,
                       "count":parts.len(), "chunk":chunk}))?;
        }
        connection.rpc("draft.apply", input.simulation.identities(), Some(input.intent),
            json!({"edit_seq":input.edit_seq,"parts_ref":parts_ref}))
    }).await
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct GridChange { mechanism_id: Option<String>, options: Value }

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GridScope { session: String, simulation: Simulation, edit_seq: u64, draft_ref: String }

#[tauri::command]
pub async fn grid_settings(window: WebviewWindow, host: State<'_, Host>, input: GridScope) -> Result<Value, Fault> {
    call(window, &host, input.session, "grid.settings", input.simulation.identities(), None,
        json!({"edit_seq":input.edit_seq,"draft_ref":input.draft_ref})).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GridPreview { scope: GridScope, change: GridChange, cursor: Option<String> }

#[tauri::command]
pub async fn grid_preview(window: WebviewWindow, host: State<'_, Host>, input: GridPreview) -> Result<Value, Fault> {
    let scope = input.scope;
    let mut data = json!({"edit_seq":scope.edit_seq,"draft_ref":scope.draft_ref,"change":input.change,"limit":24});
    if let Some(cursor) = input.cursor { data["cursor"] = json!(cursor); }
    call(window, &host, scope.session, "grid.preview", scope.simulation.identities(), None, data).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CheckInput { session: String, intent: String, simulation: Simulation, edit_seq: u64 }
#[tauri::command]
pub async fn check_plan(window: WebviewWindow, host: State<'_, Host>, input: CheckInput) -> Result<Value, Fault> {
    let simulation = input.simulation.simulation_id.clone();
    let revision = input.simulation.expected_revision;
    let plan = call(window, &host, input.session, "plan.check", input.simulation.identities(), Some(input.intent),
        json!({"edit_seq":input.edit_seq,"operation":"start","force":false,"source_ref":null})).await?;
    if plan["simulation_id"] != simulation || plan["expected_revision"] != revision || plan["edit_seq"] != input.edit_seq ||
        !plan["plan_id"].as_str().is_some_and(crate::transport::valid_id) ||
        !plan["config_digest"].as_str().is_some_and(crate::transport::valid_id) || !plan["task_count"].is_u64() {
        return Err(local_fault("InvalidServiceReply", "Plan identity or task count differs"));
    }
    Ok(plan)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlanInput { session: String, plan: PlanKey, cursor: Option<String>, limit: u16 }
#[tauri::command]
pub async fn plan_page(window: WebviewWindow, host: State<'_, Host>, input: PlanInput) -> Result<Value, Fault> {
    if !(1..=256).contains(&input.limit) { return Err(local_fault("InvalidRequest", "Invalid plan page limit")); }
    let binding = json!({"project_id":input.plan.project_id,"simulation_id":input.plan.simulation_id,
        "plan_id":input.plan.plan_id,"config_digest":input.plan.config_digest,"expected_revision":input.plan.expected_revision});
    let mut page = call(window, &host, input.session, "plan.page", input.plan.identities(), None,
        json!({"view":"tasks","cursor":input.cursor,"limit":input.limit})).await?;
    if !page["items"].as_array().is_some_and(|items| items.len() <= usize::from(input.limit)) || !page["total"].is_u64() {
        return Err(local_fault("InvalidServiceReply", "Task page size invalid"));
    }
    page["binding"] = binding;
    Ok(page)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StartInput { session: String, intent: String, plan: PlanKey, edit_seq: u64 }
#[tauri::command]
pub async fn start_run(window: WebviewWindow, host: State<'_, Host>, input: StartInput) -> Result<Value, Fault> {
    call(window, &host, input.session, "run.start", input.plan.identities(), Some(input.intent),
        json!({"edit_seq":input.edit_seq})).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CancelInput { session: String, intent: String, run_id: String, attempt_id: String }
#[tauri::command]
pub async fn cancel_attempt(window: WebviewWindow, host: State<'_, Host>, input: CancelInput) -> Result<Value, Fault> {
    let ids = Identities { run_id:Some(input.run_id), attempt_id:Some(input.attempt_id), ..Default::default() };
    call(window, &host, input.session, "attempt.cancel", ids, Some(input.intent), json!({})).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SkipInput { session: String, intent: String, run_id: String, attempt_id: String, task_id: String, case_id: String }
#[tauri::command]
pub async fn skip_task(window: WebviewWindow, host: State<'_, Host>, input: SkipInput) -> Result<Value, Fault> {
    let ids = Identities { run_id:Some(input.run_id), attempt_id:Some(input.attempt_id), ..Default::default() };
    call(window, &host, input.session, "attempt.skip", ids, Some(input.intent), json!({"task_id":input.task_id,"case_id":input.case_id})).await
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ResultRef { result_id: String, generation: String }

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SaveInput {
    session: String, intent: String, project_id: String, simulation_id: String, expected_revision: String,
    draft_ref: String, attachment_additions: Vec<ResultRef>, confirmed_removed: Vec<String>,
}
#[tauri::command]
pub async fn save_project(window: WebviewWindow, host: State<'_, Host>, input: SaveInput) -> Result<Value, Fault> {
    if input.attachment_additions.len() > 32 || input.confirmed_removed.len() > 32 {
        return Err(local_fault("InvalidRequest", "Attachment changes exceed the limit"));
    }
    let ids = Identities { project_id:Some(input.project_id), simulation_id:Some(input.simulation_id),
        expected_revision:Some(json!(input.expected_revision)), ..Default::default() };
    call(window, &host, input.session, "project.save", ids, Some(input.intent),
        json!({"draft_ref":input.draft_ref,"attachment_additions":input.attachment_additions,
               "confirmed_removed":input.confirmed_removed})).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OpenInput { session: String, intent: String, source: ResultSource }

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum ResultSource {
    Selection { handle: String },
    Attempt { project_id: String, simulation_id: String, plan_id: String, run_id: String, attempt_id: String },
}

#[tauri::command]
pub async fn open_result(window: WebviewWindow, host: State<'_, Host>, input: OpenInput) -> Result<Value, Fault> {
    let session = host.session(&window, &input.session)?;
    write_gate(&host, &input.session, &input.intent)?;
    let selection = match &input.source {
        ResultSource::Selection { handle } => {
            let resource = host.resources.lock().expect("resources").get(handle).cloned()
                .filter(|r| r.expires > Instant::now() && matches!(r.purpose, Purpose::ResultFile | Purpose::ResultDirectory)
                    && r.session.as_deref() == Some(&input.session))
                .ok_or_else(|| local_fault("Forbidden", "Result selection expired"))?;
            Some((resource.path, resource.purpose))
        },
        ResultSource::Attempt { project_id, simulation_id, plan_id, run_id, attempt_id } => {
            if [project_id, simulation_id, plan_id, run_id, attempt_id].into_iter().any(|id| !crate::transport::valid_id(id)) {
                return Err(local_fault("InvalidRequest", "Invalid attempt result identity"));
            }
            None
        }
    };
    blocking(move || {
        let connection = session.connection()?;
        let ingress;
        let relative = match (selection, input.source) {
            (Some((path, purpose)), _) => match session.workspace.resource_ref(&path) {
                Ok(relative) => relative,
                Err(_) if purpose == Purpose::ResultFile => {
                    ingress = crate::resources::PackageIngress::stage(&session.workspace.root, &path)?;
                    ingress.reference().to_owned()
                },
                Err(error) => return Err(error),
            },
            (None, ResultSource::Attempt { project_id, simulation_id, plan_id, run_id, attempt_id }) => {
                let state = connection.rpc("attempt.status", Identities {
                    project_id:Some(project_id.clone()), simulation_id:Some(simulation_id.clone()),
                    plan_id:Some(plan_id.clone()), run_id:Some(run_id.clone()), attempt_id:Some(attempt_id.clone()),
                    ..Default::default()
                }, None, json!({}))?;
                if state["project_id"] != project_id || state["simulation_id"] != simulation_id ||
                   state["plan_id"] != plan_id || state["run_id"] != run_id || state["attempt_id"] != attempt_id ||
                   !matches!(state["phase"].as_str(), Some("completed" | "partial" | "cancelled")) {
                    return Err(local_fault("NotAvailable", "Attempt has no confirmed terminal result"));
                }
                state["output_ref"].as_str().ok_or_else(|| local_fault("InvalidServiceReply", "Missing attempt output"))?.to_owned()
            },
            _ => return Err(local_fault("InvalidRequest", "Missing result selection"))
        };
        let registration = connection.rpc("resource.register", Identities::default(), Some(format!("{}.select", input.intent)),
            json!({"purpose":"result","relative":relative}))?;
        let handle = registration["resource_ref"].as_str().filter(|s| crate::transport::valid_id(s))
            .ok_or_else(|| local_fault("InvalidServiceReply", "Missing resource registration"))?;
        connection.rpc("result.open", Identities::default(), Some(input.intent), json!({"resource_ref":handle}))
    }).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SliceInput {
    session: String, result: ResultRef, series_ids: Option<Vec<String>>, window: Option<[f64;2]>,
    pixel_width: u16, plot_version: u64, offset: u64, full_rows: bool,
}
#[tauri::command]
pub async fn result_slice(window: WebviewWindow, host: State<'_, Host>, input: SliceInput) -> Result<Value, Fault> {
    if !(1..=2048).contains(&input.pixel_width) || input.plot_version == 0 ||
        !crate::transport::valid_id(&input.result.result_id) || !crate::transport::valid_id(&input.result.generation) ||
        input.series_ids.as_ref().is_some_and(|s| s.is_empty() || s.len() > 16 || s.iter().any(|id| !crate::transport::valid_id(id))) ||
        input.window.is_some_and(|[a,b]| !a.is_finite() || !b.is_finite() || a >= b)
    { return Err(local_fault("InvalidRequest", "Result slice request is out of bounds")); }
    let res = call(window, &host, input.session, "result.slice", Identities::default(), None,
        json!({"result_id":input.result.result_id,"generation":input.result.generation,"series_ids":input.series_ids,
               "window":input.window,"pixel_width":input.pixel_width,"plot_version":input.plot_version,
               "offset":input.offset,"full_rows":input.full_rows})).await?;
    if res["schema_version"] != 1 || res["generation"] != input.result.generation ||
        res["plot_version"].as_u64() != Some(input.plot_version) {
        return Err(local_fault("InvalidServiceReply", "Wrong generation or stale plot response"));
    }
    Ok(res)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DeriveInput { session: String, intent: String, result: ResultRef }
#[tauri::command]
pub async fn score_result(window: WebviewWindow, host: State<'_, Host>, input: DeriveInput) -> Result<Value, Fault> {
    call(window, &host, input.session, "result.score", Identities::default(), Some(input.intent), json!(input.result)).await
}
#[tauri::command]
pub async fn redraw_result(window: WebviewWindow, host: State<'_, Host>, input: DeriveInput) -> Result<Value, Fault> {
    call(window, &host, input.session, "result.redraw", Identities::default(), Some(input.intent), json!(input.result)).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CompareInput { session: String, result: ResultRef, other: ResultRef, cursor: Option<String>, limit: u16 }
#[tauri::command]
pub async fn compare_results(window: WebviewWindow, host: State<'_, Host>, input: CompareInput) -> Result<Value, Fault> {
    if !(1..=256).contains(&input.limit) { return Err(local_fault("InvalidRequest", "Invalid comparison page limit")); }
    call(window, &host, input.session, "result.compare", Identities::default(), None,
        json!({"result_id":input.result.result_id,"generation":input.result.generation,
            "other":input.other,"cursor":input.cursor,"limit":input.limit})).await
}
