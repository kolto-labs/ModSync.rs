# Recorded ordinary Windows desktop proof

The parent reported that hosted preflight run `49894507001` passed on Windows
2025 x64 at proof branch revision `90e9ed1`. That is environment context. This
manual branch-only workflow rechecks its own desktop before attempting ModSync.

The application source is fixed to PR #27 revision
`6141d89cb285e1171bb2d0a7e493ccd7c0dc8a44`. A separate clean checkout builds the
ordinary production desktop using `cargo +1.95.0 build --locked --lib --bin modsync
-j2`. The build receipt binds that source, Cargo.lock, compiler information,
command and executable SHA-256. The proof workflow itself must match the supplied
current branch SHA. No application sources, Rust tests or custom Rust harnesses
are changed or run.

The proof creates disposable HOME, APPDATA, LOCALAPPDATA, TEMP and settings paths.
Peer sharing, retained sharing, tray and peer mode start off. The seeded settings
directory and file receive protected current-token-user ownership and ACLs,
verified before launch, because elevated runners otherwise default to the
Administrators owner. No telemetry configuration is seeded: the GUI must actually
receive a refusal. There is no guide, acquisition, game data or automation socket.

Before the executable starts, both program-scoped inbound and outbound firewall
rules block every remote address and are checked in ActiveStore, including their
application filters. All profiles must be enabled. This is application-level
isolation, not a claim that OS resolver or runner traffic is disconnected. Compiler
and recorder dependencies are staged before proof. The recorder uses local desktop
capture only. No app child programs or downloads are requested.

Full desktop recording starts and produces frames before application launch. A
PID-owned visible HWND titled `ModSync.rs` is required. Windows UI Automation
discovers the enabled, visible button named `Keep telemetry off`; its discovered
bounds guide real `SendInput` mouse input. No direct UIA Invoke, egui bridge, fixed
coordinates or synthetic app callback replaces that input. Passing the opt-out
requires ModSync to create `telemetry_config.json` with `enabled=false`,
`user_consented=false` and `is_first_run=false`, while the ordinary GUI stays
visible. Screenshots, accessibility tree, app logs and configuration hashes
corroborate the recording.

`desktop-receipt.json` separates visible app, GUI telemetry opt-out, and continued
visibility. Missing UIA controls, inaccessible foreground, failed recording or
missing persisted refusal block the proof. After observation the isolated idle
process is terminated while recording continues, then firewall rules are removed.
This cleanup does not count as guarded Quit acceptance. The recording is bounded
to 150 seconds and the proof step to four minutes; early recording termination
blocks the result. Recorder logs/version/hash accompany the MP4.

Tray settings and Explorer icon discovery are explicitly `not_attempted` in this
bounded slice, because sharing stays off and no verified sharing owner exists.
Tray lifecycle remains `unverified`, including menu actions, hide/restore, real
Explorer restart, registration failure recovery and guarded Quit. A passed
desktop receipt cannot satisfy those acceptance cases. An actual hosted run is
still needed to establish any new application observations.

The hosted runner reported OpenGL 1.1, below the application's OpenGL 2.0
requirement. The proof stages checksum-pinned Mesa llvmpipe DLLs beside the
disposable build and verifies the loaded Gallium module and hash. The runner
does not install a system display driver. The tested executable is built from
the unchanged Windows candidate. This receipt covers software OpenGL on the
hosted VM.

The idle tray step loads explicit individual sharing and close-to-tray settings
from the isolated fixture. It queries the actual registered Explorer icon and
its accessibility entry, then clicks the icon with native input to restore a
minimized ModSync window. This checks ordinary Explorer integration without a
transfer owner. Close-to-tray during sharing, guarded quit, and Explorer
restart recovery require a separate interactive transfer proof.
