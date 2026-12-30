# CI workflows, step by step

Use this table to choose a workflow or interpret a check in a PR. For install inputs and runner setup, see [ModSync installation CI](ci-fullruns.md).

## Choose a workflow

| Workflow | File | Started by | Purpose |
| --- | --- | --- | --- |
| Build and lint ModSync | `rust-build.yml` | PR, manual run | Compile the locked CLI and check Rust on Linux and Windows. Also exercises preinstall validation and shared-source resolution. |
| Test CI tooling | `ci-tooling.yml` | PR, manual run | Test the Python helpers that drive CI and validate GitHub Actions syntax. |
| Install and compare template guides | `template-install.yml` | same-repository PR, called from `fullrun.yml` (`workflow_call`), manual run | Install original K1/K2 template guides through CLI and desktop and compare output across both patchers. |
| Run guide installation qualification | `fullrun.yml` | manual run | Choose a pinned retail guide run on the dedicated runner or call the same original-template checks used on PRs. |
| Build binaries for retail qualification | `production-build.yml` | called from retail qualification, manual run | Produce the exact-commit CLI and desktop binaries consumed by the retail jobs. |
| Release | `release.yml` | manual run, tag push (`v*.*.*`) | Builds and smoke-tests every packaged target across Linux, Windows, and macOS; optionally publishes a GitHub release and uploads to Nexus Mods when `publish` is true. |
| Pages and project roadmap | `pages.yml` | site changes on `main`, issue metadata events, schedule, manual run | Deploy the site or refresh the public roadmap from project metadata. |

## Checks on older pull requests

The old engine workflow triggered on both branch pushes and PRs. Each event
listed its own jobs, including branches of the workflow that were skipped.
The production parity workflow added a second set of build checks.

| Old check | What it did | Where to look now |
| --- | --- | --- |
| Engine quick branch checks, plan requested coverage | Chose which jobs to run for the event and pinned revisions. | Retail dispatch plans its requested scope. The PR workflows have fixed responsibilities. |
| Engine games, archives | Prepared retail game files and fetched guide archives for the installation jobs. | Retail qualification uses a disposable copy of a local clean game and acquires verified archives once per game. |
| Engine production CLI and GUI, install, comparison | Built install binaries, ran the guide for each lane, and compared installed trees. | Template installs and retail qualification each own their builds, runs, and comparisons. |
| Engine PR installation gate, branch installation result | Collapsed the previous jobs into a result for each event. | Read the original-guide comparison on PRs and the retail result on a retail dispatch. |
| Engine toolkit, credential-free tooling contracts, validate workflows | Tested CI helpers and linted Actions YAML. The additional credential-free workflow routed fork PRs. | Test CI tooling runs the same credential-free checks for all PRs. |
| Production parity production, native, required CI result | Compiled and linted the product, optionally checked native runners, and rolled up results. | Build and lint ModSync covers PRs. Release packaging checks the supported native targets. |
| Production parity tests | Optionally ran the Rust suite with and without desktop features. | The Rust suite stays frozen while full parity work is in flight. |
| Optional archive-store import, retain inputs | Seeded the archive store and saved input artifacts for later runs. | Removed from PR checks. Retail qualification can recover retained inputs during archive acquisition. |
| Engine P2P isolated devices | Exercised peer seeding between two isolated emulated devices. | The dedicated install workflows no longer include this network check. |

## Rust checks

The usual Cargo checks are `cargo fmt --all -- --check` for formatting,
`cargo clippy --locked` for lints, and `cargo test --locked` for unit,
integration, and documentation tests. Check the feature combinations that
ship. ModSync builds a default desktop-enabled binary and a CLI-only binary
with `--no-default-features`. See the [Cargo test reference](https://doc.rust-lang.org/cargo/commands/cargo-test.html)
and the [Clippy usage guide](https://doc.rust-lang.org/clippy/usage.html).

When the Rust test freeze ends, one **Test ModSync Rust code** workflow
should own both `cargo test --locked` and
`cargo test --locked --no-default-features`. Build and lint ModSync checks
production library and binary targets today. Test CI tooling owns the Python
helper tests. The two install workflows exercise the application on their
respective game inputs.

## Install and compare template guides

Each selected game has one job that builds both application variants and
installs the original guide with both patchers. Each installation gets a
fresh game root. The comparison check requires all expected receipts and
compares the baseline and installed tree hashes. The guide checks rename,
delete, and duplicate-texture cleanup in a dedicated fixture directory.
An unpaired texture and the same filename in a nested directory must survive.
Manual dispatches (or `workflow_call` from `fullrun.yml` with
`operation=template`) can optionally pass `stock_input_run_id` to admit a
reviewed `modsync-full-stock-inputs` artifact; that gate is pinned to exact
`STOCK_CONSUMER` and `STOCK_MANIFEST` digests and fails closed on newer
commits until a new reviewed bundle is produced and pinned.
Fork PRs run the separate build and tooling workflows.

## Run guide installation qualification

Choose `template` to run the original K1/K2 fixture comparison with no Steam inputs. Choose `full` or `install` to qualify the retail guide. The retail path works as follows.

1. Record exact engine and guide revisions and require a dedicated retail runner.
2. Build the selected applications and acquire the verified archive bundle
   for each game.
3. Run each selected game and application route through OdyPatcher, HoloPatcher,
   and the mod-packaged path. Each worker uses a disposable copy of its local
   retail game root.
4. Verify provenance and compare the same-run manifests for every game.
5. Require every planned build, acquisition, install, and comparison result.

See [ModSync installation CI](ci-fullruns.md) for inputs and runner setup.

## Build binaries for retail qualification

File: `.github/workflows/production-build.yml`. Started by: called by `fullrun.yml`, manual run.

### Job `production`

1. Admit exact owned head
2. Use `actions/checkout`
3. Prepare production toolchain and native libraries
4. Build once with clean environment and record exact compiled inputs
5. Stage or seal application binary and provenance after credential-free build
6. Publish application bundle and nonsecret outer metadata

## Release

File: `.github/workflows/release.yml`. Started by: manual run, tag push.

### Job `prepare`

1. Resolve version and commit (and enforce duplicate-release/tag checks when `publish` is true)

### Job `package`

Waits for: `prepare`. Matrix across Linux (`x86_64`, `aarch64`), Windows (`i686`, `x86_64`, `aarch64`), and macOS (`x86_64`, `aarch64`).

1. Use `actions/checkout`
2. Initialize retained lane identity
3. Verify exact input and install selected toolchain
4. Linux build dependencies
5. Fetch locked dependencies
6. Produce build receipt and assemble package
7. Smoke-test the packaged binary on its native runner
8. Retain source-bound receipts and artifacts, including failed lanes

### Job `github-release`

Waits for: `prepare`, `package`. Runs when `publish == 'true'`.

1. Read the target list at the release commit
2. Download the packaged targets
3. Collect release files
4. Publish the GitHub release

### Job `nexus`

Waits for: `prepare`, `github-release`. Runs when `publish == 'true'` and `nexus == 'true'`.

1. Check Nexus Mods configuration
2. Download the released package
3. Build the Nexus archive
4. Read the file description
5. Upload to Nexus Mods
6. Record the Nexus upload so a retry does not repeat it

## Pages

Pushes that change the site and manual deployment runs validate and publish
the static site. The separate roadmap job handles issue metadata
events, the six-hour refresh, and manual runs with `roadmap_only`. It reads
the default branch and updates the roadmap issue.

### Job `build`

1. Checkout
2. Refuse a site with a missing entry page or broken local links
3. Stage site for repository
4. Configure Pages
5. Upload site

### Job `deploy`

Waits for: `build`.

1. Deploy
