use crate::{Fault, local_fault};
use std::ffi::OsString;
use std::os::windows::ffi::OsStringExt;
use std::path::PathBuf;
use tauri::{Emitter, Manager, Theme, WebviewWindow, WindowEvent};
use tauri::window::{Color, Effect, EffectsBuilder};

unsafe extern "C" {
    fn gate_choose_path(window: usize, folder: i32, result: *mut u16, capacity: u32) -> i32;
    fn gate_confirm_exit(window: usize) -> i32;
    fn gate_appearance(theme: *mut i32, mica: *mut i32, rgb: *mut u8);
}

pub fn choose(window: &WebviewWindow, folder: bool) -> Result<Option<PathBuf>, Fault> {
    let hwnd = window.hwnd().map_err(|_| local_fault("HostError", "Native window unavailable"))?;
    let mut buffer = vec![0u16; 32768];
    let count = unsafe { gate_choose_path(hwnd.0 as usize, i32::from(folder), buffer.as_mut_ptr(), buffer.len() as u32) };
    if count < 0 { return Err(local_fault("HostError", "Native dialog failed")) }
    if count == 0 { return Ok(None) }
    Ok(Some(PathBuf::from(OsString::from_wide(&buffer[..count as usize]))))
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Appearance { pub name: &'static str, pub theme: Theme, pub mica: bool, pub rgb: [u8; 3] }
impl Appearance {
    pub fn current() -> Self {
        let mut theme = 0;
        let mut mica = 0;
        let mut rgb = [0; 3];
        unsafe { gate_appearance(&mut theme, &mut mica, rgb.as_mut_ptr()) };
        if cfg!(debug_assertions) && theme != 2 {
            match std::env::var("RESPECTH_GATE_THEME").as_deref() {
                Ok("dark") => { theme = 1; rgb = [32, 32, 32]; }
                Ok("light") => { theme = 0; rgb = [243, 243, 243]; }
                _ => ()
            }
        }
        Self { name: ["light", "dark", "hc"][theme as usize], theme: if theme == 1 { Theme::Dark } else { Theme::Light },
               mica: mica != 0, rgb }
    }
    pub fn color(self, transparent: bool) -> Color {
        let [r,g,b] = self.rgb;
        Color(r,g,b, if transparent { 0 } else { 255 })
    }
    pub fn data(self, epoch: u64, scale: f64) -> serde_json::Value {
        serde_json::json!({"theme": self.name,"material":if self.mica {"mica"} else {"solid"},
                           "epoch":epoch.to_string(),"reason":"system","scale":scale})
    }
}

pub fn install_tray(app: &tauri::App, window: &WebviewWindow) -> Result<(), Box<dyn std::error::Error>> {
    let show = tauri::menu::MenuItem::with_id(app, "show", "显示工作台", true, None::<&str>)?;
    let exit = tauri::menu::MenuItem::with_id(app, "exit", "退出前端…", true, None::<&str>)?;
    let menu = tauri::menu::Menu::with_items(app, &[&show, &exit])?;
    let mut tray = tauri::tray::TrayIconBuilder::with_id("respecth-gate")
        .menu(&menu)
        .tooltip("ReSpecTh")
        .on_menu_event(|app, event| {
            if let Some(window) = app.get_webview_window("main") {
                match event.id().as_ref() {
                    "show" => {
                        let _ = window.show();
                        let _ = window.set_focus();
                        let _ = window.emit_to("main", "host-activate", serde_json::json!({"kind":"show","resource":null}));
                    }
                    "exit" => {
                        let _ = window.show();
                        if window.hwnd().is_ok_and(|h| unsafe { gate_confirm_exit(h.0 as usize) } != 0) {
                            app.exit(0);
                        }
                    }
                    _ => (),
                }
            }
        });
    if let Some(icon) = app.default_window_icon() { tray = tray.icon(icon.clone()); }
    tray.build(app)?;
    let source = window.clone();
    window.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            api.prevent_close();
            let _ = source.hide();
        }
    });
    Ok(())
}

pub fn monitor(window: WebviewWindow, initial: Appearance, epoch: std::sync::Arc<std::sync::atomic::AtomicU64>) {
    std::thread::spawn(move || {
        use std::sync::atomic::Ordering;
        let mut previous = initial;
        let mut previous_scale = window.scale_factor().unwrap_or(1.);
        loop {
            std::thread::sleep(std::time::Duration::from_millis(450));
            let next = Appearance::current();
            let Ok(scale) = window.scale_factor() else { break; };
            if next == previous && scale == previous_scale { continue; }
            previous = next;
            previous_scale = scale;
            let new_epoch = epoch.fetch_add(1, Ordering::AcqRel) + 1;
            let target = window.clone();
            let _ = window.run_on_main_thread(move || {
                let _ = target.set_background_color(Some(next.color(false)));
                let _ = target.set_theme(Some(next.theme));
                let _ = target.set_effects(next.mica.then(|| EffectsBuilder::new().effect(Effect::Mica).build()));
                let _ = target.emit_to("main","host-theme",next.data(new_epoch,scale));
            });
        }
    });
}
