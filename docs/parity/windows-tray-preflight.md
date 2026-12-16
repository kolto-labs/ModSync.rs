# Windows tray desktop preflight

This branch-only manual job qualifies the hosted desktop environment for a later
real Explorer tray attempt. It does not run ModSync, download a fixture, restart
Explorer, or establish tray lifecycle acceptance. PR #27 source is unchanged.

The job requires `windows-2025` x64 and the exact current commit of
`cairo/windows-tray-preflight`. Dispatch admission binds the workflow SHA, supplied
SHA, and checkout SHA. The probe additionally requires a clean tracked checkout
and records its own script SHA-256, source commit, OS, architecture, runner image,
workflow SHA, run ID and attempt. It uses Python's standard library and inbox
PowerShell/.NET, without pip, package installation, or custom Rust code.

## Observations required for a pass

1. A nonzero, active WTS session on `WinSta0`, with matching thread and input
   desktop names. `OpenInputDesktop` success alone does not qualify the session.
2. A real `Shell_TrayWnd` owned by `explorer.exe`, a shell desktop HWND, and both
   shell owners in the probe's session. Record taskbar/desktop HWNDs and owner PIDs.
3. A desktop resolution of at least 640 by 480 and successful foreground activation
   of a harmless, temporary native STATIC window containing an EDIT control.
4. A native `SendInput` mouse click actually gives that EDIT control focus. Native
   Unicode key input then produces the exact source-derived token in the control,
   while the probe remains the foreground window. No `WM_CHAR`, callback injection,
   or direct text assignment substitutes for input.
5. A PNG captures the resulting desktop. The receipt records its SHA-256. The
   temporary window is destroyed on success or failure.

`receipt.json` reports `passed` only when all checks succeed. A failed prerequisite
reports `blocked`, exits nonzero, and attempts a diagnostic screenshot. Missing
Explorer, inaccessible desktops, focus restrictions, screenshot errors and input
failures are not passing skips. The job is bounded by step/job timeouts and always
attempts artifact upload. Inspect the PNG alongside the receipt; a screenshot
alone does not establish input delivery.

## Network and evidence boundary

The probe starts no network client or server. It launches only inbox PowerShell
for local screen capture. Checkout, GitHub job coordination and artifact upload
still require network access; this job does not claim that the whole runner or OS
is disconnected or that ambient system traffic is blocked.

The artifact is an environment preflight receipt, not a live ModSync proof. It
contains no application executable hash because no ModSync executable is built or
run. The receipt always marks `tray_lifecycle_acceptance` as `unverified`.

The next slice can launch a source-bound ModSync binary with isolated settings,
without `--automation-socket`: that bridge intentionally disables unattended
close and tray Pause eligibility. Actual tray proof still needs opt-in settings,
a settled real GUI sharing owner, native icon/menu interaction, full recording,
guarded quit, and actual Explorer restart/recovery. None of those cases is
satisfied by this preflight.

## Evidence informing this design

- [GitHub runner-images desktop investigation](https://github.com/actions/runner-images/issues/14049)
  separates interactive `WinSta0` availability from foreground failures on ARM.
- [Git for Windows UI workflow](https://github.com/git-for-windows/msys2-runtime/blob/main/.github/workflows/ui-tests.yml)
  exercises real UI input on `windows-2022` and `windows-2025`. It establishes a
  public feasibility precedent, not proof for this job or Explorer tray behavior.
- [OpenInputDesktop](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-openinputdesktop)
  can return a handle in a disconnected session, so WTS and observed input are
  checked as well.
- [SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
  is subject to integrity restrictions and reports inserted events. This probe
  additionally requires actual focus and exact resulting text.
