# CI workflows, step by step

Every workflow in `.github/workflows`, what starts it, and what each job does in order. For stage credentials and configuration details, see `docs/ci-fullruns.md`.

## Itemized list

| Workflow | File | Started by | Purpose |
| --- | --- | --- | --- |
| Build and lint ModSync | `rust-build.yml` | PR, manual run | Compile the locked CLI and check Rust on Linux and Windows. Also exercises preinstall validation and shared-source resolution. |
| Test CI tooling | `ci-tooling.yml` | PR, manual run | Test the Python helpers that drive CI and validate GitHub Actions syntax. |
| Install and compare template guides | `template-install.yml` | same-repository PR, manual run | Install original K1/K2 template guides through CLI and desktop and compare output across both patchers. |
| Qualify retail guide installs | `fullrun.yml` | manual run | Install pinned retail guides on a dedicated runner and compare each selected application route and patcher. |
| Build binaries for retail qualification | `production-build.yml` | called from retail qualification, manual run | Produce the exact-commit CLI and desktop binaries consumed by the retail jobs. |
| Release | `release.yml` | manual run, tag push (`v*.*.*`) | Builds and smoke-tests every packaged target across Linux, Windows, and macOS; optionally publishes a GitHub release and uploads to Nexus Mods when `publish` is true. |
| Pages | `pages.yml` | push to `main` (`site/**`), manual run | Validates `site/` links, binds `site/assets/site.js` to the current repository, and deploys to GitHub Pages. |

## Install and compare template guides

Each selected game has one job that builds both application variants and
installs the original guide with both patchers. Each installation gets a
fresh game root. The comparison check requires all expected receipts and
compares the baseline and installed tree hashes. Fork PRs run the separate
build and tooling workflows.

## Qualify retail guide installs

1. Record exact engine and guide revisions and require a dedicated retail runner.
2. Run tooling and Rust checks, build the selected applications, and acquire the
   verified archive bundle for each game.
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

File: `.github/workflows/pages.yml`. Started by: push, manual run.

### Job `build`

1. Checkout
2. Refuse a site with a missing entry page or broken local links
3. Stage site for repository
4. Configure Pages
5. Upload site

### Job `deploy`

Waits for: `build`.

1. Deploy
