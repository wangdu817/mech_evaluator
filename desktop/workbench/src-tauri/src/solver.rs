use crate::{blocking, json, local_fault, Fault, Host, State, Value, WebviewWindow};
use crate::business::{resource_path, Purpose, Simulation};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::os::windows::fs::MetadataExt;
use std::path::{Path, PathBuf};
use uuid::Uuid;

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Backend { Cantera, Chemkin, ChemkinCli }

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct SolverChange {
    backend: Backend,
    options: SolverOptions,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SolverOptions {
    #[serde(skip_serializing_if = "Option::is_none")]
    version: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    max_workers: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    timeout_seconds: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    retain_raw: Option<Retention>,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Retention { None, Failed, All }

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SolverScope {
    session: String,
    simulation: Simulation,
    edit_seq: u64,
    draft_ref: String,
}

fn preference_error(_: impl std::fmt::Debug) -> Fault {
    local_fault("NotAvailable", "无法读取或保存本机安装偏好")
}

fn read_binding(file: &Path) -> Result<Option<PathBuf>, Fault> {
    let metadata = match fs::symlink_metadata(file) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(preference_error(error)),
    };
    if !metadata.is_file() || metadata.file_attributes() & 0x400 != 0 || metadata.len() > 8192 {
        return Err(preference_error("invalid local preference file"));
    }
    let mut bytes = Vec::new();
    fs::File::open(file).and_then(|file| file.take(8193).read_to_end(&mut bytes)).map_err(preference_error)?;
    let path: PathBuf = serde_json::from_slice(&bytes).map_err(preference_error)?;
    if !path.is_absolute() {
        return Err(preference_error("invalid local preference path"));
    }
    Ok(Some(path))
}

fn write_binding(file: &Path, path: Option<&Path>) -> Result<(), Fault> {
    let Some(path) = path else {
        return match fs::remove_file(file) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
            result => result.map_err(preference_error),
        };
    };
    let next = file.with_extension(format!("{}.tmp", Uuid::new_v4().simple()));
    let bytes = serde_json::to_vec(path).map_err(preference_error)?;
    if bytes.len() > 8192 { return Err(preference_error("installation path exceeds the preference budget")); }
    let mut output = OpenOptions::new().write(true).create_new(true).open(&next).map_err(preference_error)?;
    let result = output.write_all(&bytes).and_then(|_| output.sync_all());
    drop(output);
    let result = result.and_then(|_| fs::rename(&next, file));
    if result.is_err() {
        let _ = fs::remove_file(next);
    }
    result.map_err(preference_error)
}

fn binding_view(path: Option<&Path>) -> Value {
    match path {
        Some(path) => json!({"mode":"explicit","display_name":path.file_name().and_then(|name| name.to_str()).unwrap_or("已选安装")}),
        None => json!({"mode":"auto","display_name":null}),
    }
}

#[tauri::command]
pub async fn solver_settings(window: WebviewWindow, host: State<'_, Host>, input: SolverScope) -> Result<Value, Fault> {
    let current = host.session(&window, &input.session)?;
    blocking(move || {
        let mut result = current.connection()?.rpc("solver.settings", input.simulation.identities(), None,
            json!({"edit_seq":input.edit_seq,"draft_ref":input.draft_ref}))?;
        result["binding"] = match current.workspace.solver_preference().and_then(|file| read_binding(&file)) {
            Ok(path) => binding_view(path.as_deref()),
            Err(_) => json!({"mode":"unavailable","display_name":"安装偏好不可读"}),
        };
        Ok(result)
    }).await
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum BindingChoice { Auto, Directory { handle: String }, Reactor { handle: String } }

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BindInput { session: String, choice: BindingChoice }

#[tauri::command]
pub async fn solver_bind(window: WebviewWindow, host: State<'_, Host>, input: BindInput) -> Result<Value, Fault> {
    let current = host.session(&window, &input.session)?;
    let path = match input.choice {
        BindingChoice::Auto => None,
        BindingChoice::Directory { handle } =>
            Some(resource_path(&host, &input.session, &handle, Purpose::SolverInstallation)?),
        BindingChoice::Reactor { handle } =>
            Some(resource_path(&host, &input.session, &handle, Purpose::SolverReactor)?),
    };
    blocking(move || {
        write_binding(&current.workspace.solver_preference()?, path.as_deref())?;
        Ok(binding_view(path.as_deref()))
    }).await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DoctorInput { scope: SolverScope, backend: Backend, version: Option<String> }

#[tauri::command]
pub async fn solver_doctor(window: WebviewWindow, host: State<'_, Host>, input: DoctorInput) -> Result<Value, Fault> {
    let scope = input.scope;
    let current = host.session(&window, &scope.session)?;
    blocking(move || {
        let binding = if matches!(input.backend, Backend::ChemkinCli) {
            read_binding(&current.workspace.solver_preference()?)?
        } else { None };
        let mut result = current.connection()?.rpc("solver.doctor", scope.simulation.identities(), None,
            json!({"edit_seq":scope.edit_seq,"draft_ref":scope.draft_ref,"backend":input.backend,
                   "version":input.version,"installation":binding}))?;
        if matches!(input.backend, Backend::ChemkinCli) {
            result["binding"] = binding_view(binding.as_deref());
        }
        Ok(result)
    }).await
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Model { Ignition, Profile, Pfr, Jsr, Flame, BurnerProfile }

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields, rename_all = "snake_case")]
struct Parameters {
    #[serde(rename = "temperature_K")]
    temperature_k: f64,
    #[serde(rename = "pressure_Pa")]
    pressure_pa: f64,
    volume_m3: f64,
    end_time_s: f64,
    sample_interval_s: f64,
    atol: f64,
    rtol: f64,
    mole_fractions: BTreeMap<String, f64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PreviewInput {
    scope: SolverScope,
    model: Model,
    version: String,
    build_id: String,
    mechanism: String,
    thermo: String,
    transport: Option<String>,
    parameters: Parameters,
}

#[tauri::command]
pub async fn solver_preview(window: WebviewWindow, host: State<'_, Host>, input: PreviewInput) -> Result<Value, Fault> {
    let scope = input.scope;
    let current = host.session(&window, &scope.session)?;
    let mechanism = resource_path(&host, &scope.session, &input.mechanism, Purpose::PreviewMechanism)?;
    let thermo = resource_path(&host, &scope.session, &input.thermo, Purpose::PreviewThermo)?;
    let transport = input.transport.as_deref()
        .map(|handle| resource_path(&host, &scope.session, handle, Purpose::PreviewTransport)).transpose()?;
    if input.parameters.mole_fractions.len() > 1024 {
        return Err(local_fault("InvalidRequest", "预览配气物种数过多"));
    }
    blocking(move || {
        let installation = read_binding(&current.workspace.solver_preference()?)?;
        current.connection()?.rpc("solver.preview", scope.simulation.identities(), None,
            json!({"edit_seq":scope.edit_seq,"draft_ref":scope.draft_ref,"model":input.model,
                   "version":input.version,"build_id":input.build_id,"installation":installation,
                   "mechanism":mechanism,"thermo":thermo,"transport":transport,"parameters":input.parameters}))
    }).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn installation_ipc_accepts_handles_and_rejects_raw_paths() {
        assert!(serde_json::from_value::<BindingChoice>(json!({"kind":"directory","handle":"example"})).is_ok());
        assert!(serde_json::from_value::<BindingChoice>(json!({"kind":"directory","path":"C:/v252"})).is_err());
        assert!(serde_json::from_value::<SolverChange>(json!({"backend":"chemkin_cli",
            "options":{"location":"C:/v252"}})).is_err());
        assert!(serde_json::from_value::<SolverChange>(json!({"backend":"chemkin_cli",
            "options":{"version":"252","retain_raw":"failed","max_workers":1}})).is_ok());
    }

    #[test]
    fn local_preference_keeps_explicit_binding_and_projects_only_a_name() {
        let temp = std::env::temp_dir().join(format!("solver-pref-{}.json", Uuid::new_v4().simple()));
        let path = std::env::temp_dir().join("unavailable").join("test-v252");
        assert_eq!(read_binding(&temp).unwrap(), None);
        write_binding(&temp, Some(&path)).unwrap();
        assert_eq!(read_binding(&temp).unwrap(), Some(path.clone()));
        assert_eq!(binding_view(Some(&path)), json!({"mode":"explicit","display_name":"test-v252"}));
        let updated = path.with_file_name("test-v251");
        write_binding(&temp, Some(&updated)).unwrap();
        assert_eq!(read_binding(&temp).unwrap(), Some(updated));
        write_binding(&temp, None).unwrap();
        assert_eq!(read_binding(&temp).unwrap(), None);
    }
}
