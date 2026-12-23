use crate::{bridge, service::Ready, Shell};
use serde_json::json;
use std::path::PathBuf;
use tauri::{
    webview::NewWindowResponse, AppHandle, Manager, Theme, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};
use tauri_plugin_dialog::DialogExt;

pub const WINDOWS: [&str; 6] = [
    "main",
    "workbench",
    "meetings",
    "memory",
    "reference-1",
    "reference-2",
];
const READERS: [&str; 2] = ["reference-1", "reference-2"];

pub fn auxiliary(label: &str) -> bool {
    label == "memory" || READERS.contains(&label)
}

// A bounded set of readers keeps PDF render budgets predictable. Reuse an
// already open edition, never evict a different one with a pending edit.
pub fn reference(app: &AppHandle, path: &str) -> Result<bool, String> {
    let desired = app.state::<Shell>().origin.local(path, READERS[0])?;
    let version = |u: &tauri::Url| {
        u.query_pairs()
            .find(|(k, _)| k == "pv")
            .map(|(_, v)| v.into_owned())
    };
    let mut free = None;
    for label in READERS {
        if let Some(window) = app.get_webview_window(label) {
            if let Ok(url) = window.url() {
                if url.path() == desired.path() && version(&url) == version(&desired) {
                    if desired
                        .query_pairs()
                        .any(|(key, _)| matches!(key.as_ref(), "page" | "evidence" | "q"))
                    {
                        show(app, label, Some(path))?;
                    } else {
                        raise(&window);
                    }
                    return Ok(true);
                }
            }
        } else if free.is_none() {
            free = Some(label);
        }
    }
    let Some(label) = free else {
        return Ok(false);
    };
    show(app, label, Some(path))?;
    Ok(true)
}

pub fn theme(mode: &str) -> Option<Theme> {
    match mode {
        "light" | "white" => Some(Theme::Light),
        "dark" | "black" => Some(Theme::Dark),
        _ => None,
    }
}

fn size_path(ready: &Ready, label: &str) -> PathBuf {
    ready
        .data
        .join("webview")
        .join(format!("{label}.size.json"))
}

pub fn save_size(w: &WebviewWindow) {
    if !WINDOWS.contains(&w.label())
        || w.is_fullscreen().unwrap_or(true)
        || w.is_minimized().unwrap_or(true)
        || w.is_maximized().unwrap_or(true)
    {
        return;
    }
    if let (Ok(size), Ok(scale)) = (w.inner_size(), w.scale_factor()) {
        let size = size.to_logical::<u32>(scale);
        let path = size_path(&w.state::<Shell>().ready, w.label());
        if let Some(dir) = path.parent() {
            if std::fs::create_dir_all(dir).is_ok() {
                let inner = [size.width, size.height];
                if std::fs::write(&path, json!(inner).to_string()).is_ok() {
                    crate::placement::save(w, &path, inner);
                }
            }
        }
    }
}

pub fn raise(w: &WebviewWindow) {
    let _ = w.show();
    let _ = w.unminimize();
    let _ = w.set_focus();
}

pub fn focused(app: &AppHandle) -> Option<WebviewWindow> {
    app.webview_windows()
        .into_values()
        .find(|w| w.is_focused().unwrap_or(false))
}

pub fn show(app: &AppHandle, label: &str, path: Option<&str>) -> Result<(), String> {
    let state = app.state::<Shell>();
    let ready = &state.ready;
    let url = state.origin.local(path.unwrap_or(&ready.page), label)?;
    if let Some(existing) = app.get_webview_window(label) {
        let resume_chat = matches!(
            (label, url.path()),
            ("meetings", "/meetings") | ("workbench", "/workbench")
        ) && url.query().is_none_or(|q| q == "win=1");
        if path.is_some() && !resume_chat {
            // Native menus also navigate a window from outside the WebView.
            // Let the active editor commit before replacing its document.
            let script = format!("window.pmDesktop?.navigate({})", json!(url.as_str()));
            existing.eval(&script).map_err(|e| e.to_string())?;
        }
        raise(&existing);
        return Ok(());
    }

    let (title, default, min) = match label {
        "main" => ("Taionis Papers".to_owned(), [1380, 900], [900, 600]),
        "workbench" => (
            format!("Taionis Papers · {}", ready.t("工作台")),
            [1440, 900],
            [960, 600],
        ),
        "meetings" => (
            format!("Taionis Papers · {}", ready.t("会议室")),
            [1240, 820],
            [720, 540],
        ),
        "memory" => (
            format!("Taionis Papers · {}", ready.t("科研记忆")),
            [1140, 800],
            [720, 540],
        ),
        "reference-1" | "reference-2" => (
            format!(
                "Taionis Papers · {} {}",
                ready.t("独立阅读"),
                if label == "reference-1" { 1 } else { 2 }
            ),
            [980, 840],
            [620, 480],
        ),
        _ => return Err("Unknown desktop window".into()),
    };
    let size_file = size_path(ready, label);
    let requested = std::fs::read(&size_file)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<[u32; 2]>(&bytes).ok())
        .unwrap_or(default);
    let placement = (label == "main" || auxiliary(label))
        .then(|| crate::placement::restore(app, &size_file, requested))
        .flatten();
    let monitor = placement
        .as_ref()
        .map(|(screen, _)| screen.clone())
        .or_else(|| app.primary_monitor().ok().flatten());
    let room = monitor
        .as_ref()
        .map(|screen| {
            let area = screen
                .work_area()
                .size
                .to_logical::<u32>(screen.scale_factor());
            [
                area.width.saturating_sub(24),
                area.height.saturating_sub(48),
            ]
        })
        .unwrap_or(default);
    let dimension = |i: usize| requested[i].clamp(min[i], room[i].max(min[i])) as f64;
    let visible = label != "main" || !ready.background;
    let origin = state.origin.clone();
    let builder = WebviewWindowBuilder::new(app, label, WebviewUrl::External(url))
        .title(title)
        .inner_size(dimension(0), dimension(1))
        .min_inner_size(min[0] as f64, min[1] as f64)
        .center()
        .visible(visible && placement.is_none())
        .focused(visible && placement.is_none())
        .theme(theme(&ready.mode))
        .initialization_script(bridge::script(ready, &state.auth, label))
        .disable_drag_drop_handler()
        .on_navigation(move |url| {
            origin.allows(url) || matches!(url.as_str(), "about:blank" | "about:srcdoc")
        })
        .on_new_window(|url, _| {
            if matches!(url.scheme(), "http" | "https" | "mailto")
                && url.username().is_empty()
                && url.password().is_none()
            {
                let _ = tauri_plugin_opener::open_url(url.as_str(), None::<&str>);
            }
            NewWindowResponse::Deny
        });
    #[cfg(target_os = "macos")]
    let builder = builder
        .transparent(true)
        .title_bar_style(tauri::TitleBarStyle::Transparent)
        .effects(
            tauri::window::EffectsBuilder::new()
                .effect(tauri::window::Effect::Sidebar)
                .state(tauri::window::EffectState::FollowsWindowActiveState)
                .build(),
        );
    #[cfg(windows)]
    let builder = builder.data_directory(ready.data.join("webview").join("WebView2"));

    let window = builder.build().map_err(|e| e.to_string())?;
    if let Some((_, position)) = placement {
        let _ = window.set_position(position);
    }
    if visible {
        raise(&window);
    }
    Ok(())
}

pub fn import(app: &AppHandle, paths: Vec<PathBuf>) {
    let paths: Vec<_> = paths
        .into_iter()
        .filter(|p| {
            p.is_absolute()
                && p.extension()
                    .and_then(|s| s.to_str())
                    .is_some_and(|s| s.eq_ignore_ascii_case("pdf"))
        })
        .collect();
    if paths.is_empty() {
        return;
    }
    if let Some(main) = app.get_webview_window("main") {
        raise(&main);
    }
    if let Err(e) = app
        .state::<Shell>()
        .service
        .send(json!({"type":"import","paths":paths}))
    {
        eprintln!("PDF import unavailable ({e})");
    }
}

pub fn import_dialog(app: &AppHandle) {
    if let Some(main) = app.get_webview_window("main") {
        raise(&main);
        let handle = app.clone();
        app.dialog()
            .file()
            .set_parent(&main)
            .add_filter("PDF", &["pdf"])
            .pick_files(move |files| {
                if let Some(files) = files {
                    import(
                        &handle,
                        files
                            .into_iter()
                            .filter_map(|f| f.into_path().ok())
                            .collect(),
                    );
                }
            });
    }
}
