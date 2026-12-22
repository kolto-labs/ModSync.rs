//! StatusNotifier integration for X11, including XWayland. Map the owned
//! window directly because an unmapped window need not receive redraw events.
use eframe::egui;
use ksni::blocking::TrayMethods;
use raw_window_handle::{HasWindowHandle, RawWindowHandle};
use std::{
    sync::{Arc, Mutex, mpsc},
    time::Duration,
};
use x11rb::protocol::xproto::ConnectionExt;
use zbus::blocking::{Connection, Proxy, connection::Builder};

fn watcher_proxy(connection: &Connection) -> zbus::Result<Proxy<'_>> {
    Proxy::new(
        connection,
        "org.kde.StatusNotifierWatcher",
        "/StatusNotifierWatcher",
        "org.freedesktop.DBus.Properties",
    )
}

fn host_registered(proxy: &Proxy<'_>) -> bool {
    proxy
        .call::<_, _, zbus::zvariant::OwnedValue>(
            "Get",
            &(
                "org.kde.StatusNotifierWatcher",
                "IsStatusNotifierHostRegistered",
            ),
        )
        .ok()
        .and_then(|value| bool::try_from(value).ok())
        == Some(true)
}

#[derive(Clone)]
pub(super) struct Window {
    id: u32,
    connection: Arc<x11rb::rust_connection::RustConnection>,
    hidden: Arc<Mutex<bool>>,
}
impl Window {
    pub fn from_creation(creation: &eframe::CreationContext<'_>) -> Option<Self> {
        let id = match creation.window_handle().ok()?.as_raw() {
            RawWindowHandle::Xlib(h) => u32::try_from(h.window).ok()?,
            RawWindowHandle::Xcb(h) => h.window.get(),
            _ => return None,
        };
        let (connection, _) = x11rb::connect(None).ok()?;
        connection.get_window_attributes(id).ok()?.reply().ok()?;
        Some(Self {
            id,
            connection: Arc::new(connection),
            hidden: Default::default(),
        })
    }
    fn hide(&self) -> bool {
        let mut hidden = self.hidden.lock().unwrap_or_else(|e| e.into_inner());
        *hidden = self
            .connection
            .unmap_window(self.id)
            .ok()
            .is_some_and(|c| c.check().is_ok());
        *hidden
    }
    fn watch_hidden_host(&self, connection: Connection) {
        let Ok(proxy) = watcher_proxy(&connection) else {
            self.restore();
            return;
        };
        while *self.hidden.lock().unwrap_or_else(|e| e.into_inner()) {
            if !host_registered(&proxy) {
                self.restore();
                break;
            }
            std::thread::sleep(Duration::from_secs(1));
        }
    }
    pub fn restore(&self) {
        let mut hidden = self.hidden.lock().unwrap_or_else(|e| e.into_inner());
        if *hidden
            && self
                .connection
                .map_window(self.id)
                .ok()
                .is_some_and(|c| c.check().is_ok())
        {
            *hidden = false;
        }
    }
}

#[derive(Clone, Copy)]
pub(super) enum Action {
    Open,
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

struct Icon {
    window: Window,
    ctx: egui::Context,
    actions: mpsc::Sender<Action>,
    status: Status,
}
impl Icon {
    fn send(&self, action: Action) {
        let _ = self.actions.send(action);
        self.window.restore();
        self.ctx.request_repaint();
    }
}
impl ksni::Tray for Icon {
    fn id(&self) -> String {
        "modsync".into()
    }
    fn title(&self) -> String {
        format!("ModSync · {}", self.status.label)
    }
    fn icon_name(&self) -> String {
        "folder-sync".into()
    }
    fn activate(&mut self, _: i32, _: i32) {
        self.send(Action::Open);
    }
    fn watcher_offline(&self, _: ksni::OfflineReason) -> bool {
        self.send(Action::Open);
        false
    }
    fn menu(&self) -> Vec<ksni::MenuItem<Self>> {
        use ksni::menu::StandardItem;
        let item = |label: &str, enabled, action| {
            StandardItem {
                label: label.into(),
                enabled,
                activate: Box::new(move |this: &mut Self| this.send(action)),
                ..Default::default()
            }
            .into()
        };
        vec![
            item(self.status.label, false, Action::Open),
            item("Open ModSync", true, Action::Open),
            item("Pause sharing", self.status.pause, Action::Pause),
            item("Resume sharing", self.status.resume, Action::Resume),
            item("Quit ModSync", true, Action::Quit),
        ]
    }
}
#[derive(Default)]
pub(super) struct Tray {
    pub window: Option<Window>,
    service: Option<(ksni::blocking::Handle<Icon>, mpsc::Receiver<Action>)>,
    status: Option<Status>,
    attempted: bool,
}
impl Tray {
    pub fn sync(&mut self, ctx: &egui::Context, enabled: bool, status: Status) {
        if !enabled {
            if let Some((handle, _)) = self.service.take() {
                if let Some(window) = &self.window {
                    window.restore();
                }
                handle.shutdown().wait();
            }
            self.attempted = false;
            self.status = None;
            return;
        }
        if let Some((handle, _)) = &self.service {
            if handle.is_closed() {
                if let Some(window) = &self.window {
                    window.restore();
                }
                self.service = None;
            } else if self.status != Some(status) {
                handle.update(|icon| icon.status = status);
                self.status = Some(status);
            }
        } else if !self.attempted
            && let Some(window) = self.window.clone()
        {
            self.attempted = true;
            let (actions, rx) = mpsc::channel();
            if let Ok(handle) = (Icon {
                window,
                ctx: ctx.clone(),
                actions,
                status,
            })
            .spawn()
            {
                self.service = Some((handle, rx));
                self.status = Some(status);
            }
        }
    }
    pub fn available(&self) -> bool {
        self.service
            .as_ref()
            .is_some_and(|(handle, _)| !handle.is_closed())
    }
    pub fn hide(&self) -> bool {
        if !self.available() {
            return false;
        }
        let Some(window) = &self.window else {
            return false;
        };
        // The watcher's D-Bus name can outlive the desktop panel. Without a
        // registered host, let the caller use the normal taskbar minimize.
        let Ok(connection) = Builder::session()
            .and_then(|builder| builder.method_timeout(Duration::from_millis(250)).build())
        else {
            return false;
        };
        if !watcher_proxy(&connection).is_ok_and(|proxy| host_registered(&proxy)) || !window.hide()
        {
            return false;
        }
        // A desktop panel can exit while its separate watcher remains alive.
        // An unmapped egui window need not redraw to observe that transition.
        let guard = window.clone();
        if self.available()
            && std::thread::Builder::new()
                .name("modsync-tray-host".into())
                .spawn(move || guard.watch_hidden_host(connection))
                .is_ok()
        {
            true
        } else {
            window.restore();
            false
        }
    }
    pub fn action(&self) -> Option<Action> {
        self.service.as_ref()?.1.try_recv().ok()
    }
}
impl Drop for Tray {
    fn drop(&mut self) {
        if let Some((handle, _)) = self.service.take() {
            handle.shutdown().wait();
        }
    }
}
