use crate::{service::Ready, windows, Shell};
use tauri::{
    menu::{AboutMetadata, Menu, MenuBuilder, MenuItemBuilder, SubmenuBuilder},
    AppHandle, Manager,
};

pub fn build(app: &AppHandle, ready: &Ready) -> tauri::Result<Menu<tauri::Wry>> {
    let item = |id: &str, title: &str, shortcut: &str| {
        MenuItemBuilder::with_id(id, ready.t(title))
            .accelerator(shortcut)
            .build(app)
    };
    let about = AboutMetadata {
        name: Some("Taionis Papers".into()),
        version: Some(env!("CARGO_PKG_VERSION").to_string()),
        short_version: Some(env!("CARGO_PKG_VERSION").to_string()),
        ..Default::default()
    };
    let primary = SubmenuBuilder::new(app, "Taionis Papers")
        .about(Some(about))
        .separator()
        .item(&item("settings", "设置", "CmdOrCtrl+,")?)
        .separator();
    #[cfg(target_os = "macos")]
    let primary = primary
        .services()
        .separator()
        .hide()
        .hide_others()
        .show_all()
        .separator();
    let primary = primary.quit_with_text(ready.t("退出 Taionis Papers")).build()?;
    let file = SubmenuBuilder::new(app, ready.t("文件"))
        .item(&item("import", "导入 PDF…", "CmdOrCtrl+O")?)
        .separator()
        .text("knowledge", ready.t("打开知识库文件夹"))
        .text("data", ready.t("打开数据文件夹"))
        .separator()
        .item(&item("close", "关闭标签页", "CmdOrCtrl+W")?)
        .build()?;
    let edit = SubmenuBuilder::new(app, ready.t("编辑"))
        .undo()
        .redo()
        .separator()
        .cut()
        .copy()
        .paste()
        .select_all()
        .build()?;
    let view = SubmenuBuilder::new(app, ready.t("视图"))
        .item(&item("sidebar", "切换侧栏", "CmdOrCtrl+Alt+S")?)
        .item(&item("quick", "快捷操作", "CmdOrCtrl+Shift+P")?)
        .separator()
        .fullscreen()
        .build()?;
    let windows = SubmenuBuilder::new(app, ready.t("窗口"))
        .minimize()
        .maximize()
        .separator()
        .item(&item("library", "论文", "CmdOrCtrl+1")?)
        .item(&item("workbench", "工作台", "CmdOrCtrl+2")?)
        .item(&item("meetings", "会议室", "CmdOrCtrl+3")?)
        .item(&item("memory", "科研记忆", "CmdOrCtrl+4")?)
        .item(&item("reference", "独立阅读", "CmdOrCtrl+Shift+N")?)
        .build()?;
    MenuBuilder::new(app)
        .items(&[&primary, &file, &edit, &view, &windows])
        .build()
}

pub fn handle(app: &AppHandle, event: tauri::menu::MenuEvent) {
    let state = app.state::<Shell>();
    match event.id().as_ref() {
        "import" => windows::import_dialog(app),
        "knowledge" => {
            let _ = tauri_plugin_opener::open_path(&state.ready.knowledge, None::<&str>);
        }
        "data" => {
            let _ = tauri_plugin_opener::open_path(&state.ready.data, None::<&str>);
        }
        "close" => {
            if let Some(window) = windows::focused(app) {
                if window.label() == "main" {
                    let _ = window.eval("if(window.pmCloseActivePaper) window.pmCloseActivePaper(); else window.pmDesktop?.api.close_window()");
                } else {
                    let _ = window.close();
                }
            }
        }
        "quick" | "reference" => {
            if let Some(window) = windows::focused(app) {
                let script = if event.id().as_ref() == "reference" {
                    "window.pmDetachReader?.()"
                } else {
                    "window.pmJump?.(true)"
                };
                let _ = window.eval(script);
            }
        }
        "sidebar" => {
            if let Some(main) = app.get_webview_window("main") {
                windows::raise(&main);
                let _ = main.eval("window.pmDesktopSidebar?.toggle()");
            }
        }
        "settings" | "workbench" | "meetings" | "memory" | "library" => {
            let item = event.id().as_ref();
            let (label, path) = match item {
                "settings" => ("main", "/settings"),
                "workbench" => ("workbench", "/workbench?win=1"),
                "meetings" => ("meetings", "/meetings?win=1"),
                "memory" => ("memory", "/memory"),
                _ => ("main", "/"),
            };
            if label != "main" {
                if let Some(window) = app.get_webview_window(label) {
                    windows::raise(&window);
                    return;
                }
            }
            let app = app.clone();
            std::thread::spawn(move || {
                if let Err(e) = windows::show(&app, label, Some(path)) {
                    eprintln!("Cannot open {label}: {e}");
                }
            });
        }
        #[cfg(windows)]
        "show" => {
            if let Some(w) = app.get_webview_window("main") {
                windows::raise(&w);
            }
        }
        #[cfg(windows)]
        "quit" => app.exit(0),
        _ => {}
    }
}

#[cfg(windows)]
pub fn tray(app: &AppHandle, ready: &Ready) -> tauri::Result<()> {
    use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
    let menu = MenuBuilder::new(app)
        .text("show", ready.t("显示 Taionis Papers"))
        .text("knowledge", ready.t("打开知识库文件夹"))
        .separator()
        .text("quit", ready.t("退出 Taionis Papers"))
        .build()?;
    let mut tray = TrayIconBuilder::new()
        .tooltip("Taionis Papers")
        .menu(&menu)
        .show_menu_on_left_click(false);
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.on_tray_icon_event(|tray, event| {
        if matches!(
            event,
            TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            }
        ) {
            if let Some(w) = tray.app_handle().get_webview_window("main") {
                windows::raise(&w);
            }
        }
    })
    .build(app)?;
    Ok(())
}
