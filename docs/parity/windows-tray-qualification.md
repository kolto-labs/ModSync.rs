# Windows tray source qualification

Base: `89bc6a863591c9c58bd633734973f128842e781e` (branch `pge-god/release-parity`).

This slice adds an opt-in Windows notification-area implementation alongside
the Linux StatusNotifier tray and macOS menu bar sharing controls. It does not
establish native Windows acceptance.

## Implementation

- Existing `peerCloseToTray` remains false unless explicitly enabled. The existing
  keep-sharing and taskbar settings remain prerequisites.
- The shared UI poller supplies sharing status and menu enablement. Native menu
  actions return to the existing Open/Pause/Resume/Quit handling, including its
  checks for protected work and unsaved changes. Quit does not terminate directly.
- A dedicated thread owns a hidden top-level Win32 callback window, its native
  message loop, and a one-second timer. It is not a message-only window because
  Explorer broadcasts `TaskbarCreated` to top-level windows.
- `Shell_NotifyIconW(NIM_ADD)` and `NIM_SETVERSION` must both succeed before the
  service can authorize hiding. `Tray::hide` also requires a running, enabled
  service. Registration failure retains taskbar behavior.
- The GUI thread hides its own HWND synchronously. A shared visibility lock
  serializes hide against loss-of-registration recovery. Native callbacks use
  `ShowWindowAsync` to restore the real application HWND without waiting on egui
  redraw. They request repaint and deliver actions through a channel afterward.
- The timer uses `NIM_MODIFY` to check the icon while the app is hidden. Failure
  makes the service unavailable and restores the application. `TaskbarCreated`
  likewise restores first and attempts fresh registration; it never re-hides.
- Failed native menu creation or foreground activation restores the application.
  The menu copies status before entering the nested native menu loop, so callbacks
  can re-enter without borrowing mutable state or retaining a status lock.
- Cancelling the native context menu restores keyboard focus to the tray icon
  via `Shell_NotifyIconW(NIM_SETFOCUS, &self.icon(hwnd))` (from reference commit
  `4796ae1e`).
- `WM_NCCREATE` stores the window user-data pointer using
  `SetWindowLongPtrW(hwnd, GWLP_USERDATA, create.lpCreateParams as _)` so both
  64-bit and 32-bit (`i686-pc-windows-msvc`) Windows targets compile cleanly
  under `windows-sys 0.61.2`.
- Disable and shutdown request worker exit without blocking the GUI on shell IPC.
  Worker cleanup removes the icon, destroys its receiver window and unregisters
  its unique window class. Another worker cannot start until the old one exits.
- Packaged builds use icon resource 1. Ordinary builds fall back to Windows'
  shared application icon. Windows controls placement in the overflow area.

## Local host verification status

On this Linux host:

- `cargo fmt --all -- --check`, Linux default (`desktop`) and
  `--no-default-features` production `--locked` builds (`--lib --bin modsync -j2`),
  and `--locked` Clippy (`-D warnings`) are verified locally.
- `x86_64-w64-mingw32-dlltool` and MinGW Windows headers are not installed on
  this host, so Windows cross-compilation (`x86_64-pc-windows-gnu`) and native
  Windows acceptance items (1–8) remain deferred to Windows/MinGW-equipped CI or
  native Windows sessions.
- No Rust tests or custom Rust harnesses were created, modified, compiled, or
  executed (`AGENTS.md` Rust test freeze).

The existing hosted `fullrun.yml` lint lane installs MinGW and checks both
production feature modes with Windows GNU Clippy. Both must pass on the final
source revision before integration. A Linux build cannot compile the new
Windows-only module. The release package's `--version` smoke cannot qualify tray
interaction.

## Required native Windows acceptance

Use the exact source-bound Windows package or production binary and an isolated
sharing fixture. Retain source revision, executable SHA-256, OS/architecture,
settings, action outcomes and visible evidence. Do not use a user's mod/game tree.

1. Begin with tray opt-in disabled. Confirm ordinary taskbar behavior and no tray
   item. Enable keep-sharing, taskbar continuation and the explicit tray setting.
2. Observe the ModSync tooltip and status menu. Exercise keyboard and mouse Open,
   Pause, Resume and Quit. Confirm current status and enablement agree with the
   sharing panel after each action. Pausing must not itself quit the application.
3. Close the window during an eligible active transfer. Confirm it hides only
   after registration and Open restores it even while hidden egui is not drawing.
   Confirm a queued protocol delivery also restores it.
4. Disable opt-in and re-enable it, including quickly during registration. Confirm
   native worker shutdown, visible recovery and no duplicate or stale icon.
5. While hidden, restart Explorer in the isolated native desktop. Confirm ModSync
   becomes visible. If re-registration succeeds, it must stay visible until the
   user closes it again. If registration fails, taskbar fallback remains available.
6. Exercise shell/icon unavailability. Confirm the timer or broadcast restores a
   hidden app, and that initial registration failure never authorizes hiding.
7. Attempt Quit during protected work and with unsaved changes. Confirm the
   existing confirmation flow appears; cancelling keeps work alive. Confirm an
   allowed quit completes the existing worker shutdown and removes the tray icon.
8. Relaunch from the saved isolated settings and verify explicit opt-in persistence.
   Review both packaged-icon and ordinary-build fallback-icon cases.

Native Explorer restart and registration-failure handling remain unverified.
Hosted compilation alone does not close these acceptance items.

## Official API references

- [Notification area lifecycle and version 4](https://learn.microsoft.com/en-us/windows/win32/shell/notification-area)
- [TaskbarCreated broadcast and icon recreation](https://learn.microsoft.com/en-us/windows/win32/shell/taskbar)
- [TrackPopupMenu foreground and benign-message requirements](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-trackpopupmenu)

## Request and intent

"I want a bounded, explicitly enabled Windows tray that reuses current sharing
controls and close protections, keeps me able to recover the window, preserves
Linux behavior, and leaves macOS for a separate change. I need production build
evidence and clearly stated native acceptance gaps before integration."

The inferred broader objective is to qualify transparent background sharing on
Windows without treating a successful package build as proof of usable tray
behavior.
