//! Restore the main window on its previous display when that layout still exists.
//! The existing logical size file stays readable by older PaperMap releases.
use serde::{Deserialize, Serialize};
use std::path::Path;
use tauri::{AppHandle, Monitor, PhysicalPosition, WebviewWindow};

#[derive(Serialize, Deserialize)]
struct Placement {
    screen: [i32; 2],
    scale: f64,
    origin: [i32; 2],
    inner: [u32; 2],
    outer: [u32; 2],
}

impl Placement {
    fn clamp(&self, start: [i32; 2], room: [u32; 2]) -> Option<PhysicalPosition<i32>> {
        // Clamp the entire outer rectangle, including native titlebar and borders.
        // Fail closed on malformed dimensions or a now much smaller display.
        let axis = |i: usize| {
            if self.outer[i] == 0 || self.outer[i] > room[i] {
                return None;
            }
            let end = start[i].checked_add(i32::try_from(room[i] - self.outer[i]).ok()?)?;
            Some(self.origin[i].clamp(start[i], end))
        };
        Some(PhysicalPosition::new(axis(0)?, axis(1)?))
    }
}

pub fn save(window: &WebviewWindow, size_file: &Path, inner: [u32; 2]) {
    if window.label() != "main" && !crate::windows::auxiliary(window.label()) {
        return;
    }
    if let (Ok(Some(screen)), Ok(pos), Ok(outer)) = (
        window.current_monitor(),
        window.outer_position(),
        window.outer_size(),
    ) {
        let saved = Placement {
            screen: [screen.position().x, screen.position().y],
            scale: screen.scale_factor(),
            origin: [pos.x, pos.y],
            inner,
            outer: [outer.width, outer.height],
        };
        if let Ok(data) = serde_json::to_vec(&saved) {
            let _ = std::fs::write(size_file.with_extension("position.json"), data);
        }
    }
}

pub fn restore(
    app: &AppHandle,
    size_file: &Path,
    inner: [u32; 2],
) -> Option<(Monitor, PhysicalPosition<i32>)> {
    let saved: Placement =
        serde_json::from_slice(&std::fs::read(size_file.with_extension("position.json")).ok()?)
            .ok()?;
    if saved.inner != inner {
        return None;
    }
    let screen = app.available_monitors().ok()?.into_iter().find(|m| {
        [m.position().x, m.position().y] == saved.screen && m.scale_factor() == saved.scale
    })?;
    let area = screen.work_area();
    let position = saved.clamp(
        [area.position.x, area.position.y],
        [area.size.width, area.size.height],
    )?;
    Some((screen, position))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_positions_and_clamps_to_new_dock_and_menu_bounds() {
        let mut saved = Placement {
            screen: [-1920, 0],
            scale: 1.0,
            origin: [-1730, 115],
            inner: [1270, 820],
            outer: [1270, 850],
        };
        let clamp = |p: &Placement| p.clamp([-1920, 40], [1920, 1000]);
        assert_eq!(clamp(&saved), Some(PhysicalPosition::new(-1730, 115)));
        saved.origin = [-150, -1440];
        assert_eq!(clamp(&saved), Some(PhysicalPosition::new(-1270, 40)));
        saved.origin = [i32::MIN, i32::MAX];
        assert_eq!(clamp(&saved), Some(PhysicalPosition::new(-1920, 190)));
        saved.outer[0] = 2200;
        assert!(clamp(&saved).is_none());
        saved.outer[0] = 0;
        assert!(clamp(&saved).is_none());
    }
}
