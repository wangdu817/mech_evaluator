fn main() {
    println!("cargo:rerun-if-changed=commands.txt");
    println!("cargo:rerun-if-changed=capabilities/default.json");
    println!("cargo:rerun-if-changed=tauri.conf.json");
    println!("cargo:rerun-if-changed=../dist");
    println!("cargo:rerun-if-changed=native/windows.c");
    println!("cargo:rerun-if-changed=native/ui.inc");
    cc::Build::new().flag("/utf-8").file("native/windows.c").compile("gate_windows");
    let commands: Vec<_> = include_str!("commands.txt").lines().collect();
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(Box::leak(commands.into_boxed_slice()))),
    ).expect("build Tauri application manifest");
}
