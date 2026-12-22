//! AppKit sharing controls. The minimized window remains available in the Dock.
use eframe::egui;
use objc2::{DefinedClass, MainThreadOnly, define_class, msg_send, rc::Retained, sel};
use objc2_app_kit::{
    NSApplication, NSMenu, NSMenuItem, NSStatusBar, NSStatusBarButton, NSStatusItem,
    NSVariableStatusItemLength, NSView, NSWindow,
};
use objc2_foundation::{MainThreadMarker, NSObject, NSObjectProtocol, NSString};
use raw_window_handle::{HasWindowHandle, RawWindowHandle};
use std::sync::mpsc;

#[derive(Clone)]
pub(super) struct Window(Retained<NSWindow>);

impl Window {
    pub fn from_creation(creation: &eframe::CreationContext<'_>) -> Option<Self> {
        MainThreadMarker::new()?;
        let RawWindowHandle::AppKit(handle) = creation.window_handle().ok()?.as_raw() else {
            return None;
        };
        // The live creation handle borrows AppKit's NSView. Retain its window
        // on the main thread before letting that borrow expire.
        let view = unsafe { handle.ns_view.cast::<NSView>().as_ref() };
        view.window().map(Self)
    }

    #[allow(deprecated)] // This activation method supports older macOS versions.
    fn restore(&self) {
        NSApplication::sharedApplication(self.0.mtm()).activateIgnoringOtherApps(true);
        self.0.deminiaturize(None);
        self.0.makeKeyAndOrderFront(None);
    }
}

#[derive(Clone, Copy)]
pub(super) enum Action {
    Open = 1,
    Pause,
    Resume,
    Quit,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) struct Status {
    pub label: &'static str,
    pub pause: bool,
    pub resume: bool,
}

struct MenuState {
    window: Window,
    context: egui::Context,
    actions: mpsc::Sender<Action>,
}

define_class!(
    // NSObject has no extra subclass invariants. AppKit invokes our actions
    // and owns the associated window on the main thread.
    #[unsafe(super = NSObject)]
    #[thread_kind = MainThreadOnly]
    #[ivars = MenuState]
    struct ModSyncSharingMenu;

    unsafe impl NSObjectProtocol for ModSyncSharingMenu {}

    impl ModSyncSharingMenu {
        #[unsafe(method(modSyncSharingAction:))]
        fn perform(&self, sender: &NSMenuItem) {
            let action = match sender.tag() {
                1 => Action::Open,
                2 => Action::Pause,
                3 => Action::Resume,
                4 => Action::Quit,
                _ => return,
            };
            let state = self.ivars();
            state.window.restore();
            if state.actions.send(action).is_ok() {
                state.context.request_repaint();
            }
        }
    }
);

struct Menu {
    bar: Retained<NSStatusBar>,
    item: Retained<NSStatusItem>,
    button: Retained<NSStatusBarButton>,
    status: Retained<NSMenuItem>,
    pause: Retained<NSMenuItem>,
    resume: Retained<NSMenuItem>,
    _target: Retained<ModSyncSharingMenu>,
    actions: mpsc::Receiver<Action>,
}

impl Menu {
    fn new(window: Window, context: egui::Context) -> Option<Self> {
        let main = MainThreadMarker::new()?;
        let bar = NSStatusBar::systemStatusBar();
        let item = bar.statusItemWithLength(NSVariableStatusItemLength);
        let Some(button) = item.button(main) else {
            bar.removeStatusItem(&item);
            return None;
        };
        let title = NSString::from_str("ModSync");
        button.setTitle(&title);
        let (actions, receiver) = mpsc::channel();
        let allocated = ModSyncSharingMenu::alloc(main).set_ivars(MenuState {
            window,
            context,
            actions,
        });
        let target: Retained<ModSyncSharingMenu> = unsafe { msg_send![super(allocated), init] };
        let menu = NSMenu::initWithTitle(NSMenu::alloc(main), &title);
        menu.setAutoenablesItems(false);
        let add = |label: &str, action: Option<Action>| {
            // The only selector passed here belongs to the retained target and
            // accepts the NSMenuItem supplied by AppKit.
            let entry = unsafe {
                NSMenuItem::initWithTitle_action_keyEquivalent(
                    NSMenuItem::alloc(main),
                    &NSString::from_str(label),
                    action.map(|_| sel!(modSyncSharingAction:)),
                    &NSString::from_str(""),
                )
            };
            if let Some(action) = action {
                unsafe { entry.setTarget(Some(&target)) };
                entry.setTag(action as isize);
            }
            entry.setEnabled(matches!(action, Some(Action::Open | Action::Quit)));
            menu.addItem(&entry);
            entry
        };
        let status = add("Sharing unavailable", None);
        add("Open ModSync", Some(Action::Open));
        let pause = add("Pause sharing", Some(Action::Pause));
        let resume = add("Resume sharing", Some(Action::Resume));
        add("Quit ModSync", Some(Action::Quit));
        item.setMenu(Some(&menu));
        Some(Self {
            bar,
            item,
            button,
            status,
            pause,
            resume,
            _target: target,
            actions: receiver,
        })
    }

    fn set_status(&self, status: Status) {
        self.status.setTitle(&NSString::from_str(status.label));
        self.button.setToolTip(Some(&NSString::from_str(&format!(
            "ModSync · {}",
            status.label
        ))));
        self.pause.setEnabled(status.pause);
        self.resume.setEnabled(status.resume);
    }
}

impl Drop for Menu {
    fn drop(&mut self) {
        self.item.setMenu(None);
        self.bar.removeStatusItem(&self.item);
    }
}

#[derive(Default)]
pub(super) struct Tray {
    pub window: Option<Window>,
    menu: Option<Menu>,
    status: Option<Status>,
}

impl Tray {
    pub fn sync(&mut self, context: &egui::Context, enabled: bool, status: Status) {
        if !enabled {
            self.menu = None;
            self.status = None;
            return;
        }
        if self.menu.is_none()
            && let Some(window) = self.window.clone()
        {
            self.menu = Menu::new(window, context.clone());
        }
        if self.status != Some(status)
            && let Some(menu) = &self.menu
        {
            menu.set_status(status);
            self.status = Some(status);
        }
    }

    pub fn available(&self) -> bool {
        self.menu.as_ref().is_some_and(|menu| menu.item.isVisible())
    }

    pub fn action(&self) -> Option<Action> {
        self.menu.as_ref()?.actions.try_recv().ok()
    }
}
