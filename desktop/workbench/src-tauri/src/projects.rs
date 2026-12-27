use crate::{Fault, Host, Identities, State, Value, WebviewWindow, blocking, json, local_fault};
use crate::business::{call, resource_path, write_gate, Purpose};
use crate::transport::valid_id;
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ProjectRead {
    session: String,
    project_id: String,
    cursor: Option<String>,
}

fn project_ids(project_id: Option<String>, revision: Option<String>) -> Result<Identities, Fault> {
    if project_id.as_ref().is_some_and(|value| !valid_id(value)) {
        return Err(local_fault("InvalidRequest", "Project identifier is invalid"));
    }
    Ok(Identities { project_id, expected_revision: revision.map(Value::String), ..Default::default() })
}

#[tauri::command]
pub async fn open_project(window: WebviewWindow, host: State<'_, Host>, input: ProjectRead) -> Result<Value, Fault> {
    let ProjectRead { session, project_id, cursor } = input;
    let ids = project_ids(Some(project_id.clone()), None)?;
    let result = call(window, &host, session, "project.open", ids, None,
        json!({"view":"simulations","cursor":cursor,"limit":32})).await?;
    if result["project_id"] != project_id || result["revision"].as_str().is_none() ||
        !result["items"].as_array().is_some_and(|items| items.len() <= 32) {
        return Err(local_fault("InvalidServiceReply", "Project page identity differs"));
    }
    Ok(result)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CreateProject { session: String, intent: String, name: String }

#[tauri::command]
pub async fn create_project(window: WebviewWindow, host: State<'_, Host>, input: CreateProject) -> Result<Value, Fault> {
    call(window, &host, input.session, "project.update", Identities::default(), Some(input.intent),
        json!({"name":input.name})).await
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ProjectVersion { project_id: String, expected_revision: String }
impl ProjectVersion {
    fn ids(self) -> Result<Identities, Fault> {
        project_ids(Some(self.project_id), Some(self.expected_revision))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CreateSimulation {
    session: String, intent: String, project: ProjectVersion,
    name: String, copy: Option<String>,
}

#[tauri::command]
pub async fn create_simulation(window: WebviewWindow, host: State<'_, Host>, input: CreateSimulation) -> Result<Value, Fault> {
    let target = host.session(&window, &input.session)?;
    write_gate(&host, &input.session, &input.intent)?;
    let ids = input.project.ids()?;
    if input.copy.as_ref().is_some_and(|id| !valid_id(id)) {
        return Err(local_fault("InvalidRequest", "Simulation identifier is invalid"));
    }
    blocking(move || {
        let conn = target.connection()?;
        let mut simulation = json!({"name":input.name});
        if let Some(source) = input.copy {
            let mut cursor = Value::Null;
            loop {
                let page = conn.rpc("project.open", Identities { project_id:ids.project_id.clone(), ..Default::default() },
                    None, json!({"view":"simulations","cursor":cursor,"limit":32}))?;
                if Some(&page["revision"]) != ids.expected_revision.as_ref() {
                    return Err(local_fault("RevisionConflict", "Source project changed during copy"));
                }
                let items = page["items"].as_array()
                    .ok_or_else(|| local_fault("InvalidServiceReply", "Simulation page is invalid"))?;
                if let Some(item) = items.iter().find(|item| item["simulation_id"] == source) {
                    for field in ["settings", "selection", "mechanisms", "grid_overrides", "draft", "result_policy", "required_inputs"] {
                        if let Some(value) = item.get(field) {
                            simulation[field] = value.clone();
                        }
                    }
                    break;
                }
                let next = page["next_cursor"].clone();
                if next.is_null() {
                    return Err(local_fault("NotAvailable", "Source simulation is not saved"));
                }
                if next == cursor || !next.is_string() {
                    return Err(local_fault("InvalidServiceReply", "Invalid simulation cursor"));
                }
                cursor = next;
            }
        }
        conn.rpc("simulation.save", ids, Some(input.intent), json!({"simulation":simulation,"activate":true}))
    }).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ConfigureDraft {
    session: String, intent: String, project_id: String, simulation_id: String,
    expected_revision: u64, edit_seq: u64, datasets: Vec<String>, mechanisms: Vec<String>,
}

#[tauri::command]
pub async fn configure_draft(window: WebviewWindow, host: State<'_, Host>, input: ConfigureDraft) -> Result<Value, Fault> {
    let target = host.session(&window, &input.session)?;
    write_gate(&host, &input.session, &input.intent)?;
    if !(1..=24).contains(&input.datasets.len()) || !(1..=24).contains(&input.mechanisms.len()) ||
        !valid_id(&input.project_id) || !valid_id(&input.simulation_id) {
        return Err(local_fault("InvalidRequest", "Choose 1–24 datasets and 1–24 mechanisms for this simulation"));
    }
    let datasets = input.datasets.iter().map(|handle| resource_path(&host, &input.session, handle, Purpose::Dataset))
        .collect::<Result<Vec<_>, _>>()?;
    let mechanisms = input.mechanisms.iter().map(|handle| resource_path(&host, &input.session, handle, Purpose::Mechanism))
        .collect::<Result<Vec<_>, _>>()?;
    blocking(move || {
        let datasets = datasets.iter().map(|file| target.workspace.resource_ref(file)).collect::<Result<Vec<_>, _>>()?;
        let mechanisms = mechanisms.iter().enumerate().map(|(index, file)| {
            Ok(json!({"id":format!("M{:02}",index+1),"path":target.workspace.resource_ref(file)?}))
        }).collect::<Result<Vec<_>, Fault>>()?;
        let mechanism_ids:Vec<_> = mechanisms.iter().map(|item| item["id"].clone()).collect();
        let output = format!("runs/{}/{}", input.project_id, input.simulation_id);
        let ids = Identities { project_id: Some(input.project_id), simulation_id: Some(input.simulation_id),
            expected_revision: Some(json!(input.expected_revision)), ..Default::default() };
        target.connection()?.rpc("draft.apply", ids, Some(input.intent),
            json!({"edit_seq":input.edit_seq,"draft":{"config":{"schema_version":2,"datasets":datasets,
                "mechanisms":mechanisms,"selector":{"datasets":[],"mechanisms":mechanism_ids},"output":output,"solver":{"backend":"cantera"},
                "workers":2,"grid":{"enabled":false}}}}))
    }).await
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all="snake_case")]
enum ArchiveMode { InputsAndSimulationsOnly, All, Selected }
impl ArchiveMode {
    fn wire(self) -> &'static str {
        match self {
            Self::InputsAndSimulationsOnly => "inputs_and_simulations_only",
            Self::All => "with_all_saved_batches",
            Self::Selected => "with_selected_batches",
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ArchivePreview { session: String, project: ProjectVersion, mode: ArchiveMode, selected: Vec<String> }

#[tauri::command]
pub async fn preview_archive(window: WebviewWindow, host: State<'_, Host>, input: ArchivePreview) -> Result<Value, Fault> {
    call(window, &host, input.session, "archive.preview", input.project.ids()?, None,
        json!({"mode":input.mode.wire(),"selected":input.selected})).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SaveAsProject {
    session: String, intent: String, project: ProjectVersion,
    name: String, mode: ArchiveMode, selected: Vec<String>,
}
#[tauri::command]
pub async fn save_as_project(window: WebviewWindow, host: State<'_, Host>, input: SaveAsProject) -> Result<Value, Fault> {
    call(window, &host, input.session, "project.save_as", input.project.ids()?, Some(input.intent),
        json!({"name":input.name,"mode":input.mode.wire(),"selected":input.selected})).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ArchiveExport {
    session: String, intent: String, project: ProjectVersion, simulation_id: Option<String>,
    filename: String, mode: ArchiveMode, selected: Vec<String>,
}

fn archive_name(name: &str, suffix: &str) -> Result<String, Fault> {
    let stem = name.strip_suffix(suffix)
        .filter(|stem| !stem.is_empty() && stem.len() <= 120 &&
            stem.chars().all(|c| c.is_alphanumeric() || matches!(c, '_' | '-' | ' ')) &&
            stem.trim() == *stem)
        .ok_or_else(|| local_fault("InvalidRequest", "Use a simple archive name with the expected suffix"))?;
    Ok(format!("exchange/{stem}{suffix}"))
}

#[tauri::command]
pub async fn export_project(window: WebviewWindow, host: State<'_, Host>, input: ArchiveExport) -> Result<Value, Fault> {
    let mut ids = input.project.ids()?;
    if input.simulation_id.as_ref().is_some_and(|id| !valid_id(id)) {
        return Err(local_fault("InvalidRequest", "Simulation identifier is invalid"));
    }
    ids.simulation_id = input.simulation_id;
    let archive = archive_name(&input.filename, if ids.simulation_id.is_some() {".ptsim.zip"} else {".ptproj.zip"})?;
    let payload = if ids.simulation_id.is_some() { json!({"archive":archive}) } else {
        json!({"archive":archive,"mode":input.mode.wire(),"selected":input.selected})
    };
    call(window, &host, input.session, "archive.export", ids, Some(input.intent), payload).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SettingsInput { session: String, project_id: String, simulation_id: String }

#[tauri::command]
pub async fn save_settings(window: WebviewWindow, host: State<'_, Host>, input: SettingsInput) -> Result<Value, Fault> {
    let mut ids = project_ids(Some(input.project_id), None)?;
    if !valid_id(&input.simulation_id) {
        return Err(local_fault("InvalidRequest", "Simulation identifier is invalid"));
    }
    ids.simulation_id = Some(input.simulation_id);
    call(window, &host, input.session, "settings.export", ids, None, json!({})).await
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn archive_names_are_bounded_to_exchange() {
        assert_eq!(archive_name("科学 A.ptproj.zip", ".ptproj.zip").unwrap(), "exchange/科学 A.ptproj.zip");
        for name in ["../a.ptproj.zip", "a\\b.ptproj.zip", "C:a.ptproj.zip", ".ptproj.zip", "a.ptsim.zip"] {
            assert!(archive_name(name, ".ptproj.zip").is_err());
        }
    }
}
