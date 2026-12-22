//! Opt-in Win32 notification area integration. A dedicated native message loop
//! restores the application without relying on redraws of a hidden egui window.
use eframe::egui;
use raw_window_handle::{HasWindowHandle, RawWindowHandle};
use std::{
    ptr::{null, null_mut},
    sync::{Arc, Mutex, mpsc},
    thread::JoinHandle,
};
use windows_sys::Win32::{
    Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM},
    System::LibraryLoader::GetModuleHandleW,
    UI::{Shell::*, WindowsAndMessaging::*},
};

const CALLBACK: u32 = WM_APP + 1;
const WAKE: u32 = WM_APP + 2;
const TIMER: usize = 1;
const NIN_KEYSELECT: u32 = NIN_SELECT | NINF_KEY;

#[derive(Default)]
struct Visibility {
    registered: bool,
    hidden: bool,
}

#[derive(Clone)]
pub(super) struct Window {
    // Store the owned application's HWND as an integer to cross the native
    // worker boundary. The application owns it for the lifetime of Tray.
    hwnd: isize,
    visibility: Arc<Mutex<Visibility>>,
}

impl Window {
    pub fn from_creation(creation: &eframe::CreationContext<'_>) -> Option<Self> {
        let RawWindowHandle::Win32(handle) = creation.window_handle().ok()?.as_raw() else {
            return None;
        };
        Some(Self {
            hwnd: handle.hwnd.get(),
            visibility: Default::default(),
        })
    }

    pub fn restore(&self) {
        let mut visibility = self.visibility.lock().unwrap_or_else(|e| e.into_inner());
        self.restore_locked(&mut visibility);
    }

    fn restore_locked(&self, visibility: &mut Visibility) {
        // Async avoids waiting for the egui event thread from a native callback.
        // ShowWindowAsync posts native window work even while egui is not drawing.
        unsafe {
            let command = if IsIconic(self.hwnd as HWND) != 0 {
                SW_RESTORE
            } else {
                SW_SHOW
            };
            if ShowWindowAsync(self.hwnd as HWND, command) != 0 {
                visibility.hidden = false;
            }
        }
    }

    fn unavailable(&self) {
        let mut visibility = self.visibility.lock().unwrap_or_else(|e| e.into_inner());
        visibility.registered = false;
        if visibility.hidden {
            // A failed post leaves hidden set so cleanup can try again.
            self.restore_locked(&mut visibility);
        }
    }

    fn available(&self) -> bool {
        self.visibility
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .registered
    }

    fn hide(&self) -> bool {
        let mut visibility = self.visibility.lock().unwrap_or_else(|e| e.into_inner());
        if !visibility.registered || unsafe { IsWindow(self.hwnd as HWND) } == 0 {
            return false;
        }
        // Called on the GUI thread, so hiding completes before returning. Loss
        // of registration takes this same lock before restoring the HWND.
        unsafe {
            ShowWindow(self.hwnd as HWND, SW_HIDE);
            visibility.hidden = IsWindowVisible(self.hwnd as HWND) == 0;
        }
        visibility.hidden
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

enum Command {
    Status(Status),
    Stop,
}

struct Native {
    window: Window,
    ctx: egui::Context,
    actions: mpsc::Sender<Action>,
    commands: Mutex<mpsc::Receiver<Command>>,
    status: Mutex<Status>,
    taskbar_created: u32,
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(Some(0)).collect()
}

impl Native {
    fn send(&self, action: Action) {
        self.window.restore();
        unsafe {
            SetForegroundWindow(self.window.hwnd as HWND);
        }
        let _ = self.actions.send(action);
        self.ctx.request_repaint();
    }

    fn icon(&self, hwnd: HWND) -> NOTIFYICONDATAW {
        let mut data: NOTIFYICONDATAW = unsafe { std::mem::zeroed() };
        data.cbSize = std::mem::size_of::<NOTIFYICONDATAW>() as u32;
        data.hWnd = hwnd;
        data.uID = 1;
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP;
        data.uCallbackMessage = CALLBACK;
        unsafe {
            // Packaged builds embed the reviewed application icon as resource 1.
            // Ordinary Cargo builds use the shared Windows application icon.
            data.hIcon = LoadIconW(GetModuleHandleW(null()), 1usize as _);
            if data.hIcon.is_null() {
                data.hIcon = LoadIconW(null_mut(), IDI_APPLICATION);
            }
        }
        let status = *self.status.lock().unwrap_or_else(|e| e.into_inner());
        let tip = wide(&format!("ModSync · {}", status.label));
        // NOTIFYICONDATAW is packed on Win32 x86. Build the text locally so
        // no Rust reference points into an unaligned structure field.
        let mut tooltip = [0u16; 128];
        let length = tip.len().min(tooltip.len() - 1);
        tooltip[..length].copy_from_slice(&tip[..length]);
        data.szTip = tooltip;
        data
    }

    fn register(&self, hwnd: HWND) -> bool {
        let mut data = self.icon(hwnd);
        let success = unsafe {
            if data.hIcon.is_null() || Shell_NotifyIconW(NIM_ADD, &data) == 0 {
                false
            } else {
                data.Anonymous.uVersion = NOTIFYICON_VERSION_4;
                if Shell_NotifyIconW(NIM_SETVERSION, &data) == 0 {
                    Shell_NotifyIconW(NIM_DELETE, &data);
                    false
                } else {
                    true
                }
            }
        };
        self.window
            .visibility
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .registered = success;
        if !success {
            self.window.unavailable();
        }
        self.ctx.request_repaint();
        success
    }

    fn refresh(&self, hwnd: HWND) {
        if self.window.available()
            && unsafe { Shell_NotifyIconW(NIM_MODIFY, &self.icon(hwnd)) } == 0
        {
            self.window.unavailable();
            self.ctx.request_repaint();
        }
    }

    fn commands(&self, hwnd: HWND) {
        let commands: Vec<_> = self
            .commands
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .try_iter()
            .collect();
        for command in commands {
            match command {
                Command::Status(status) => {
                    *self.status.lock().unwrap_or_else(|e| e.into_inner()) = status;
                    self.refresh(hwnd);
                }
                Command::Stop => unsafe {
                    EndMenu();
                    PostQuitMessage(0);
                },
            }
        }
    }

    fn menu(&self, hwnd: HWND) {
        // Copy status and release its lock before user32 enters a nested message
        // loop. Callbacks can re-enter this window procedure while the menu is up.
        let status = *self.status.lock().unwrap_or_else(|e| e.into_inner());
        unsafe {
            let menu = CreatePopupMenu();
            if menu.is_null() {
                self.send(Action::Open);
                return;
            }
            let mut ok = true;
            for (id, label, enabled) in [
                (0, status.label, false),
                (1, "Open ModSync", true),
                (2, "Pause sharing", status.pause),
                (3, "Resume sharing", status.resume),
                (4, "Quit ModSync", true),
            ] {
                ok &= AppendMenuW(
                    menu,
                    MF_STRING | if enabled { MF_ENABLED } else { MF_GRAYED },
                    id,
                    wide(label).as_ptr(),
                ) != 0;
            }
            let mut point = POINT { x: 0, y: 0 };
            ok &= GetCursorPos(&mut point) != 0;
            let chosen = if ok && SetForegroundWindow(hwnd) != 0 {
                let chosen = TrackPopupMenu(
                    menu,
                    TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON,
                    point.x,
                    point.y,
                    0,
                    hwnd,
                    null(),
                );
                PostMessageW(hwnd, WM_NULL, 0, 0);
                if chosen == 0 {
                    Shell_NotifyIconW(NIM_SETFOCUS, &self.icon(hwnd));
                }
                chosen
            } else {
                1
            };
            DestroyMenu(menu);
            match chosen {
                1 => self.send(Action::Open),
                2 => self.send(Action::Pause),
                3 => self.send(Action::Resume),
                4 => self.send(Action::Quit),
                _ => {}
            }
        }
    }
}

// The pointer stored in GWLP_USERDATA refers to a boxed Native that outlives
// the native window. It is only borrowed immutably; mutable state uses locks
// which are released before calls that can re-enter this callback.
unsafe extern "system" fn procedure(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    unsafe {
        if message == WM_NCCREATE {
            let create = &*(lparam as *const CREATESTRUCTW);
            // The Win32 binding aliases this to SetWindowLongW on 32-bit Windows.
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, create.lpCreateParams as _);
        }
        let pointer = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *const Native;
        if !pointer.is_null() {
            let native = &*pointer;
            if message == native.taskbar_created {
                // Explorer lost the icon. Recover visibly before attempting to
                // re-register. Re-registration never automatically hides again.
                native.window.unavailable();
                native.register(hwnd);
                return 0;
            }
            match message {
                CALLBACK => {
                    match (lparam as u32) & 0xffff {
                        NIN_SELECT | NIN_KEYSELECT => native.send(Action::Open),
                        WM_CONTEXTMENU => native.menu(hwnd),
                        _ => {}
                    }
                    return 0;
                }
                WAKE => {
                    native.commands(hwnd);
                    return 0;
                }
                WM_TIMER if wparam == TIMER => {
                    native.commands(hwnd);
                    native.refresh(hwnd);
                    return 0;
                }
                WM_CLOSE | WM_DESTROY => {
                    native.window.unavailable();
                    native.ctx.request_repaint();
                    PostQuitMessage(0);
                    return 0;
                }
                _ => {}
            }
        }
        DefWindowProcW(hwnd, message, wparam, lparam)
    }
}

struct WorkerWindow<'a> {
    hwnd: HWND,
    native: &'a Native,
    instance: HINSTANCE,
    class_name: &'a [u16],
}

impl Drop for WorkerWindow<'_> {
    fn drop(&mut self) {
        self.native.window.unavailable();
        self.native.ctx.request_repaint();
        unsafe {
            Shell_NotifyIconW(NIM_DELETE, &self.native.icon(self.hwnd));
            KillTimer(self.hwnd, TIMER);
            DestroyWindow(self.hwnd);
            UnregisterClassW(self.class_name.as_ptr(), self.instance);
        }
    }
}

fn run(native: Native, ready: mpsc::SyncSender<isize>) {
    let native = Box::new(native);
    unsafe {
        let instance = GetModuleHandleW(null());
        let class_name = wide(&format!("ModSyncNotificationArea-{}", uuid::Uuid::new_v4()));
        let class = WNDCLASSW {
            lpfnWndProc: Some(procedure),
            hInstance: instance,
            lpszClassName: class_name.as_ptr(),
            ..std::mem::zeroed()
        };
        if RegisterClassW(&class) == 0 {
            native.window.unavailable();
            return;
        }
        let hwnd = CreateWindowExW(
            0,
            class_name.as_ptr(),
            wide("ModSync tray").as_ptr(),
            0,
            0,
            0,
            0,
            0,
            null_mut(),
            null_mut(),
            instance,
            &*native as *const Native as _,
        );
        if hwnd.is_null() {
            native.window.unavailable();
            UnregisterClassW(class_name.as_ptr(), instance);
            return;
        }
        let _cleanup = WorkerWindow {
            hwnd,
            native: &native,
            instance,
            class_name: &class_name,
        };
        // Use a hidden top-level window, not HWND_MESSAGE: the latter does not
        // receive Explorer's broadcast TaskbarCreated recovery message.
        if native.taskbar_created == 0
            || SetTimer(hwnd, TIMER, 1000, None) == 0
            || !native.register(hwnd)
            || ready.send(hwnd as isize).is_err()
        {
            return;
        }
        let mut message: MSG = std::mem::zeroed();
        while GetMessageW(&mut message, null_mut(), 0, 0) > 0 {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
}

struct Service {
    hwnd: isize,
    commands: mpsc::Sender<Command>,
    actions: mpsc::Receiver<Action>,
    worker: JoinHandle<()>,
    stopping: bool,
}

struct Pending {
    initialized: mpsc::Receiver<isize>,
    commands: mpsc::Sender<Command>,
    actions: mpsc::Receiver<Action>,
    worker: JoinHandle<()>,
    stopping: bool,
}

impl Service {
    fn command(&self, command: Command) -> bool {
        self.commands.send(command).is_ok()
            && unsafe { PostMessageW(self.hwnd as HWND, WAKE, 0, 0) } != 0
    }
}

#[derive(Default)]
pub(super) struct Tray {
    pub window: Option<Window>,
    service: Option<Service>,
    pending: Option<Pending>,
    attempted: bool,
    status: Option<Status>,
}

impl Tray {
    pub fn sync(&mut self, ctx: &egui::Context, enabled: bool, status: Status) {
        if !enabled {
            self.stop();
            self.attempted = false;
            return;
        }
        if let Some(service) = &self.service {
            if service.worker.is_finished() {
                self.stop();
                ctx.request_repaint();
            } else if !service.stopping && self.status != Some(status) {
                if service.command(Command::Status(status)) {
                    self.status = Some(status);
                } else {
                    self.stop();
                }
            }
        } else if self.pending.is_none()
            && !self.attempted
            && let Some(window) = self.window.clone()
        {
            self.attempted = true;
            let (commands, rx) = mpsc::channel();
            let (actions, action_rx) = mpsc::channel();
            let (ready, initialized) = mpsc::sync_channel(1);
            let native = Native {
                window,
                ctx: ctx.clone(),
                actions,
                commands: Mutex::new(rx),
                status: Mutex::new(status),
                taskbar_created: unsafe { RegisterWindowMessageW(wide("TaskbarCreated").as_ptr()) },
            };
            if let Ok(worker) = std::thread::Builder::new()
                .name("modsync-win-tray".into())
                .spawn(move || run(native, ready))
            {
                // Registration can involve Explorer IPC; never block the GUI
                // waiting for it. The ready channel is polled on future redraws.
                self.pending = Some(Pending {
                    initialized,
                    commands,
                    actions: action_rx,
                    worker,
                    stopping: false,
                });
            }
        }
        self.poll_pending();
        if self.pending.is_some() || self.service.as_ref().is_some_and(|s| s.stopping) {
            ctx.request_repaint_after(std::time::Duration::from_millis(100));
        }
    }

    fn poll_pending(&mut self) {
        if let Some(pending) = &self.pending {
            match pending.initialized.try_recv() {
                Ok(hwnd) => {
                    let pending = self.pending.take().expect("pending tray exists");
                    let service = Service {
                        hwnd,
                        commands: pending.commands,
                        actions: pending.actions,
                        worker: pending.worker,
                        stopping: pending.stopping,
                    };
                    if service.stopping {
                        service.command(Command::Stop);
                    }
                    self.service = Some(service);
                }
                Err(mpsc::TryRecvError::Disconnected) if pending.worker.is_finished() => {
                    self.pending = None;
                }
                _ => {}
            }
        }
    }

    pub fn available(&self) -> bool {
        self.service
            .as_ref()
            .is_some_and(|service| !service.stopping && !service.worker.is_finished())
            && self.window.as_ref().is_some_and(Window::available)
    }

    pub fn hide(&self) -> bool {
        self.available() && self.window.as_ref().is_some_and(Window::hide)
    }

    pub fn action(&self) -> Option<Action> {
        self.service.as_ref()?.actions.try_recv().ok()
    }

    fn stop(&mut self) {
        if let Some(window) = &self.window {
            window.unavailable();
        }
        if let Some(service) = &mut self.service {
            if !service.stopping {
                service.stopping = true;
                service.command(Command::Stop);
            }
            if service.worker.is_finished() {
                self.service = None;
            }
        }
        if let Some(pending) = &mut self.pending {
            if !pending.stopping {
                pending.stopping = true;
                let _ = pending.commands.send(Command::Stop);
            }
            if pending.worker.is_finished() {
                self.pending = None;
            }
        }
        self.status = None;
    }
}

impl Drop for Tray {
    fn drop(&mut self) {
        self.stop();
    }
}
