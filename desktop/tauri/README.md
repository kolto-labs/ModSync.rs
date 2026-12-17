# KOTOR Mod Installer desktop app

ModSync's Tauri 2 desktop interface was originally implemented by
Christopher van Rooyen (@ChristopherVR) in historical PR 84 and restored in
[PR #35](https://github.com/kolto-labs/ModSync.rs/pull/35).

The React app lives under `src/`. The route and event contract lives in
`src/lib/api.ts`, and `src/lib/tauri.ts` connects it to the desktop host.
A future web host can implement that same contract and reuse the React views.
The browser build currently has no web service for installation.

The desktop crate uses the shared Rust engine with its default GUI feature
disabled. Build it from this directory, using its own lockfiles.

## Layout

- `src/` the React interface. `src/lib/api.ts` sends each request to the
  `api_request` Tauri command and receives live events as the `ws-event`
  window event.
- `src-tauri/src/api.rs` serves the requests on top of the `modsync` library;
  `builds.rs`, `pipeline.rs`, `library.rs` and `extras.rs` hold the larger
  routes, `state.rs` and `prefs.rs` the app state and saved settings.
- `CHANGELOG.md` holds the notes shown in What's New.

## What each view uses

- Builds: `builds::Catalog` for the build list (plus instruction files opened
  from the computer), `Guide::load_for_install_preserving_selection` to read a
  build (for a community build with steps shipped in `resources/overlays`,
  `overlays.rs` merges them in with `merge::preview` before drafting), `selection` for the chosen mods and their options. Check runs the
  download (`download_orchestrator`), then works out steps for mods that have
  none from their downloads (`drafts.rs`: `archive_generation::resolved::generate`,
  `draft::review::review_verified_drafts`, which clears a draft only when a
  replay of its archive reproduces it, and `generate_local_with_cancel`), then
  `Engine::validate_report_with_options_observed`; Install runs them again and
  then `Engine::install_observed_report` into the game install's library
  (`with_component_checkpoints`, `with_managed_deployment`). Pause and Resume
  set the run's pause flag (`Settings::paused`, `RunSettings::paused`), which
  holds between downloads and between mods. Restore uses `recovery::restore`.
  Import folder and dropped archives use `import::prepare` and then the same
  check and install. Nexus mods that need the site's "Mod Manager Download"
  click make the app claim nxm:// links (`protocol_registration::owned`, never
  over another app's handler) until they arrive; a click while the app is open
  reaches it through `single_instance` (or `native_url` on macOS, with the
  scheme declared in `src-tauri/Info.plist`), and the link downloads into the
  mods folder with `download_orchestrator::nxm_target`.
- Mod details: `mod_info::fetch` and `mod_info::fetch_image` (served through
  the `kmm-image` protocol).
- Installed mods: `deployment::Service` (`management_status`, `deploy_report`,
  `manage`, `remove_from_library`, `duplicates`).
- Conflicts: the selected mods' `Restrictions` (mods the build says not to
  combine) and `conflicts::Presentation` of the engine's conflict analysis, as
  kept by `library::set_analysis`: Check stores the selection and, when it
  passes, `Engine::analyze_conflicts` of it (the shared install simulation;
  the mod installed last in the build's order is the copy the game uses).
  Resolve dismisses a conflict (kept in the app's settings) or turns off the
  losing mods that are installed; a losing mod that is not installed is left
  for the player to leave out of the selection.
- Settings: game installs are ModSync profiles (`profiles::Store`, found ones
  from `game_locator::find_installs`); DeadlyStream sign-in uses
  `deadlystream_account::sign_in` (the signed-in session, never the password, is
  kept in the system credential store with `keyring` and checked at start with
  `check_session`, and downloads use it); the Nexus key is checked with
  `updates::NexusClient`; the patcher choice, spoiler-free mode, mod folder,
  Nexus key and widescreen filtering (`filterDownloadsByResolution`, with the
  size of the monitor the app is on, as in the ModSync desktop app) are shared
  ModSync settings; updates use `app_update`.

`MODSYNC_SETTINGS_DIR` keeps all settings in another folder, for example while
trying the app with test folders.

## Build and run

Install the repository's Rust toolchain, Node 24, and the
[Tauri prerequisites for your platform](https://v2.tauri.app/start/prerequisites/).
On Linux this includes GTK 3 and WebKitGTK 4.1 development packages. On Windows
use the MSVC Rust target and WebView2.

```sh
cd desktop/tauri
npm ci
npm run tauri -- dev
```

Build a standalone executable with the interface embedded:

```sh
npm run build
cargo build --locked --manifest-path src-tauri/Cargo.toml --features tauri/custom-protocol
```

The executable is under `src-tauri/target/debug/` unless you set
`CARGO_TARGET_DIR`. Settings offers a link to the GitHub release notes.
The built-in OdyPatcher can run without granting external process access. Enable
external programs in the Patcher settings only for a guide or patcher you trust.
Desktop release artifacts and signed updates require their own release setup.

To compile on GitHub's macOS and Windows runners, dispatch the existing
**Build and lint ModSync** workflow with **Also build Tauri on macOS and Windows** enabled.
Pull requests build Tauri on Linux in the same workflow.

## Licensing

The files under `src/` and the icons come from kotor-mod-manager
(GPL-3.0-only); ModSync.rs is under BSL 1.1.
