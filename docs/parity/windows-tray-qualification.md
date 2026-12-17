# Windows tray source qualification

Base: `75bd3989f7371f72acf8313ab8da832b91f0947b`.

This slice adds an opt-in Windows notification-area implementation. It does not
establish native acceptance and does not change macOS or the X11 implementation.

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
- Disable and shutdown request worker exit without blocking the GUI on shell IPC.
  Worker cleanup removes the icon, destroys its receiver window and unregisters
  its unique window class. Another worker cannot start until the old one exits.
- Packaged builds use icon resource 1. Ordinary builds fall back to Windows'
  shared application icon. Windows controls placement in the overflow area.

## Local checks

The following completed successfully in the isolated checkout:

```text
cargo fmt --all -- --check
git diff --check
cargo metadata --locked --offline --no-deps --format-version 1
cargo +1.95.0 fetch --locked --target x86_64-pc-windows-gnu
cargo +1.95.0 fetch --locked
```

The actual Windows production build was attempted:

```text
CARGO_TARGET_DIR=/tmp/modsync-windows-tray-target cargo +1.95.0 build --locked --offline --target x86_64-pc-windows-gnu --lib --bin modsync -j2
```

It stopped before application compilation in `windows-sys` with:

```text
error: error calling dlltool 'x86_64-w64-mingw32-dlltool': No such file or directory (os error 2)
```

The host also lacks MinGW gcc/g++ and Windows headers. This is a build-tooling
blocker, not a successful cross-check. Local logs are
`/tmp/modsync-windows-tray-build.log` and
`/tmp/modsync-windows-tray-fetch.log`. No Rust tests or custom Rust harnesses ran.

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
