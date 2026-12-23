fn main() {
    let attributes = tauri_build::Attributes::new()
        .app_manifest(tauri_build::AppManifest::new().commands(&["native_action"]));
    tauri_build::try_build(attributes).expect("PaperMap desktop configuration");
}
