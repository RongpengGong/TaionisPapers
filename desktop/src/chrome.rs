//! Match the system title bar to the two sRGB colours at the top of the
//! active PaperMap theme. Keep AppKit's controls and single-click dragging.
use block2::RcBlock;
use objc2::runtime::AnyObject;
use objc2::{
    define_class, msg_send, rc::Retained, sel, AnyThread, DefinedClass, MainThreadMarker,
    MainThreadOnly,
};
use objc2_app_kit::{
    NSAccessibility, NSAutoresizingMaskOptions as Resize, NSButton, NSCellImagePosition, NSColor,
    NSEvent, NSEventMask, NSEventModifierFlags as Mods, NSEventType, NSGradient, NSImage,
    NSLayoutAttribute, NSTitlebarAccessoryViewController, NSTitlebarSeparatorStyle, NSView,
    NSWindow, NSWindowButton, NSWindowOrderingMode, NSWindowStyleMask as Style,
    NSWindowTitleVisibility,
};
use objc2_foundation::{ns_string, NSPoint, NSRect, NSSize, NSString};
use std::cell::{Cell, OnceCell};
use std::ptr::NonNull;
use tauri::{AppHandle, Manager, WebviewWindow};

type Stops = [[u8; 3]; 2];

struct TitleState {
    stops: Cell<Stops>,
    // Both frames belong to this window only. A manually resized window
    // becomes the new starting size on the next double-click.
    frames: Cell<Option<(NSRect, NSRect)>>,
}

define_class!(
    #[unsafe(super(NSView))]
    #[ivars = TitleState]
    struct PaperMapTitleTint;

    impl PaperMapTitleTint {
        // This view only paints. AppKit retains its normal hit targets.
        #[unsafe(method(hitTest:))]
        fn hit_test(&self, _: NSPoint) -> *mut NSView {
            std::ptr::null_mut()
        }

        #[unsafe(method(drawRect:))]
        fn draw(&self, _: NSRect) {
            let [left, right] = self.ivars().stops.get().map(|rgb| {
                let [r, g, b] = rgb.map(|c| f64::from(c) / 255.);
                NSColor::colorWithSRGBRed_green_blue_alpha(r, g, b, 1.)
            });
            if let Some(gradient) = NSGradient::initWithStartingColor_endingColor(
                NSGradient::alloc(), &left, &right,
            ) {
                gradient.drawInRect_angle(self.bounds(), 0.);
            }
        }
    }
);

define_class!(
    #[unsafe(super(NSButton))]
    #[ivars = AppHandle]
    struct PaperMapSidebarButton;

    impl PaperMapSidebarButton {
        #[unsafe(method(togglePaperMapSidebar:))]
        fn toggle(&self, _: &AnyObject) {
            if let Some(main) = self.ivars().get_webview_window("main") {
                let _ = main.eval("window.pmDesktopSidebar?.toggle()");
            }
        }
    }
);

fn titlebar(window: &NSWindow) -> Option<Retained<NSView>> {
    let close = window.standardWindowButton(NSWindowButton::CloseButton)?;
    // SAFETY: AppKit owns both views for the lifetime of the live native
    // window. Walk the current hierarchy on the main thread only. No private
    // view names, cached pointers or changes to the system button frames.
    let frame = unsafe { window.contentView()?.superview()? };
    let mut rail = unsafe { close.superview()? };
    while rail != frame && rail.bounds().size.width < window.frame().size.width - 1. {
        rail = unsafe { rail.superview()? };
    }
    (rail != frame).then_some(rail)
}

fn tint(window: &NSWindow, stops: Stops, mtm: MainThreadMarker) -> Option<()> {
    let rail = titlebar(window)?;
    for child in rail.subviews().iter() {
        if let Some(view) = child.downcast_ref::<PaperMapTitleTint>() {
            if view.ivars().stops.replace(stops) != stops {
                view.setNeedsDisplay(true);
            }
            return Some(());
        }
    }
    let this = PaperMapTitleTint::alloc(mtm).set_ivars(TitleState {
        stops: Cell::new(stops),
        frames: Cell::new(None),
    });
    // SAFETY: the subclass inherits NSView's designated initializer.
    let view: Retained<PaperMapTitleTint> =
        unsafe { msg_send![super(this), initWithFrame: rail.bounds()] };
    view.setAutoresizingMask(Resize::ViewWidthSizable | Resize::ViewHeightSizable);
    view.setAccessibilityElement(false);
    rail.addSubview_positioned_relativeTo(&view, NSWindowOrderingMode::Below, None);
    monitor_title_clicks(mtm);
    Some(())
}

fn sidebar(window: &NSWindow, app: &AppHandle, label: Option<&str>, mtm: MainThreadMarker) -> bool {
    let label = label
        .filter(|s| !s.is_empty() && s.len() <= 192)
        .map(NSString::from_str);
    for accessory in window.titlebarAccessoryViewControllers().iter() {
        let view = accessory.view();
        if let Some(button) = view.downcast_ref::<PaperMapSidebarButton>() {
            button.setEnabled(label.is_some());
            button.setToolTip(label.as_deref());
            button.setAccessibilityLabel(label.as_deref());
            return true;
        }
    }
    let Some(label) = label else {
        return false;
    };
    let Some(image) = NSImage::imageWithSystemSymbolName_accessibilityDescription(
        ns_string!("sidebar.left"),
        Some(&label),
    ) else {
        return false;
    };
    let frame = NSRect::new(NSPoint::new(0., 0.), NSSize::new(46., 24.));
    let this = PaperMapSidebarButton::alloc(mtm).set_ivars(app.clone());
    // SAFETY: NSButton's initializer takes an NSRect. The non-retained
    // target is the button itself and the selector accepts one sender.
    let button: Retained<PaperMapSidebarButton> = unsafe {
        let button: Retained<PaperMapSidebarButton> = msg_send![super(this), initWithFrame: frame];
        button.setTarget(Some(&button));
        button.setAction(Some(sel!(togglePaperMapSidebar:)));
        button
    };
    button.setTitle(ns_string!(""));
    button.setImage(Some(&image));
    button.setImagePosition(NSCellImagePosition::ImageOnly);
    button.setBordered(false);
    button.setToolTip(Some(&label));
    button.setAccessibilityLabel(Some(&label));
    let accessory =
        NSTitlebarAccessoryViewController::init(NSTitlebarAccessoryViewController::alloc(mtm));
    accessory.setView(&button);
    accessory.setLayoutAttribute(NSLayoutAttribute::Left);
    window.setTitleVisibility(NSWindowTitleVisibility::Hidden);
    window.addTitlebarAccessoryViewController(&accessory);
    true
}

pub fn update(webview: &WebviewWindow, stops: Stops, label: Option<&str>) {
    let Some(mtm) = MainThreadMarker::new() else {
        return;
    };
    let Ok(handle) = webview.ns_window() else {
        return;
    };
    // SAFETY: this is Tauri's live NSWindow. Retain while editing the
    // hierarchy synchronously on the main thread only.
    let Some(window) = (unsafe { Retained::retain(handle.cast::<NSWindow>()) }) else {
        return;
    };
    if !objc2::available!(macos = 11.0) {
        return;
    }
    window.setTitlebarSeparatorStyle(NSTitlebarSeparatorStyle::None);
    if webview.label() == "main" && sidebar(&window, webview.app_handle(), label, mtm) {
        let _ = webview.eval("document.documentElement?.setAttribute('data-native-sidebar','')");
    }
    tint(&window, stops, mtm);
}

fn inside(point: NSPoint, rect: NSRect) -> bool {
    (rect.origin.x..rect.origin.x + rect.size.width).contains(&point.x)
        && (rect.origin.y..rect.origin.y + rect.size.height).contains(&point.y)
}

fn same_frame(a: NSRect, b: NSRect) -> bool {
    (a.origin.x - b.origin.x).abs() < 1.
        && (a.origin.y - b.origin.y).abs() < 1.
        && (a.size.width - b.size.width).abs() < 1.
        && (a.size.height - b.size.height).abs() < 1.
}

fn restored_frame(current: NSRect, saved: Option<(NSRect, NSRect)>) -> Option<NSRect> {
    let (original, filled) = saved?;
    same_frame(current, filled).then_some(original)
}

fn double_click(count: isize, modifiers: Mods) -> bool {
    count >= 2
        && count % 2 == 0
        && !modifiers.intersects(Mods::Control | Mods::Command | Mods::Shift | Mods::Option)
}

fn toggle_titlebar(window: &NSWindow, point: NSPoint) -> Option<()> {
    let style = window.styleMask();
    if !style.contains(Style::Resizable)
        || style.contains(Style::FullScreen)
        || window.inLiveResize()
        || window.isSheet()
        || window.attachedSheet().is_some()
    {
        return None;
    }
    let rail = titlebar(window)?;
    if !inside(point, rail.convertRect_toView(rail.bounds(), None))
        || inside(point, window.contentLayoutRect())
    {
        return None;
    }
    for id in [
        NSWindowButton::CloseButton,
        NSWindowButton::MiniaturizeButton,
        NSWindowButton::ZoomButton,
    ] {
        if let Some(button) = window.standardWindowButton(id) {
            if inside(point, button.convertRect_toView(button.bounds(), None)) {
                return None;
            }
        }
    }
    for accessory in window.titlebarAccessoryViewControllers().iter() {
        let view = accessory.view();
        if inside(point, view.convertRect_toView(view.bounds(), None)) {
            return None;
        }
    }

    // The marker restricts this to PaperMap windows. Never resize a dialog,
    // a WebView, or a window owned by a different native component.
    let children = rail.subviews();
    let view = children
        .iter()
        .find_map(|v| v.downcast::<PaperMapTitleTint>().ok())?;
    let frames = &view.ivars().frames;
    let current = window.frame();
    let work_area = window.screen()?.visibleFrame();
    if let Some(original) = restored_frame(current, frames.take()) {
        window.setFrame_display(original, true);
    } else if same_frame(current, work_area) {
        // AppKit may already have zoomed this window from the Window menu.
        window.zoom(None);
    } else {
        window.setFrame_display(work_area, true);
        frames.set(Some((current, window.frame())));
    }
    Some(())
}

fn monitor_title_clicks(mtm: MainThreadMarker) {
    // One application-local monitor, no global mouse hooks or system settings.
    // It consumes only the second click and its matching release. Single clicks
    // and drags continue through the original title bar.
    thread_local! {
        static MONITOR: OnceCell<Option<Retained<AnyObject>>> = const { OnceCell::new() };
    }
    MONITOR.with(|monitor| {
        monitor.get_or_init(|| {
            let consumed = Cell::new(None);
            let block = RcBlock::new(move |raw: NonNull<NSEvent>| {
                // SAFETY: AppKit borrows the current event for this synchronous call.
                let event = unsafe { raw.as_ref() };
                let handled = if event.r#type() == NSEventType::LeftMouseUp {
                    consumed.take() == Some(event.windowNumber())
                } else {
                    consumed.set(None);
                    let handled = double_click(event.clickCount(), event.modifierFlags())
                        && event
                            .window(mtm)
                            .and_then(|window| toggle_titlebar(&window, event.locationInWindow()))
                            .is_some();
                    if handled {
                        consumed.set(Some(event.windowNumber()));
                    }
                    handled
                };
                if handled {
                    std::ptr::null_mut()
                } else {
                    raw.as_ptr()
                }
            });
            // SAFETY: only the original event or nil is returned. AppKit copies
            // the block and delivers local mouse events on the main thread.
            unsafe {
                NSEvent::addLocalMonitorForEventsMatchingMask_handler(
                    NSEventMask::LeftMouseDown | NSEventMask::LeftMouseUp,
                    &block,
                )
            }
        });
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn frame(x: f64, y: f64, w: f64, h: f64) -> NSRect {
        NSRect::new(NSPoint::new(x, y), NSSize::new(w, h))
    }

    #[test]
    fn double_click_preserves_single_clicks_drags_and_shortcuts() {
        assert!(!double_click(1, Mods::empty()));
        assert!(double_click(2, Mods::empty()));
        assert!(!double_click(3, Mods::empty()));
        assert!(double_click(4, Mods::empty()));
        for modifier in [Mods::Control, Mods::Command, Mods::Option, Mods::Shift] {
            assert!(!double_click(2, modifier));
        }
    }

    #[test]
    fn titlebar_bounds_do_not_extend_into_reader() {
        let top = frame(0., 800., 1400., 32.);
        assert!(inside(NSPoint::new(700., 816.), top));
        assert!(!inside(NSPoint::new(700., 799.5), top));
        assert!(!inside(NSPoint::new(1400., 816.), top));
    }

    #[test]
    fn restore_keeps_screen_offset_and_respects_manual_resizing() {
        let original = frame(-1550., 80., 1280., 890.);
        let filled = frame(-1920., 60., 1920., 995.);
        let saved = Some((original, filled));
        assert_eq!(restored_frame(filled, saved), Some(original));
        assert_eq!(
            restored_frame(frame(-1919.5, 60., 1920., 995.), saved),
            Some(original)
        );
        assert_eq!(restored_frame(frame(-1920., 60., 1460., 840.), saved), None);
        assert_eq!(restored_frame(frame(0., 60., 1920., 995.), saved), None);
        assert_eq!(restored_frame(filled, None), None);
    }
}
