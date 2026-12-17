# ModSync installation CI

## Pull requests

**ModSync CI** (`modsync-ci.yml`) checks the exact PR head. Same-repository PRs
run both original Odyssey templates. Each game job generates fresh roots
with the pinned `kq` revision and runs four installations: CLI and desktop
with OdyPatcher and HoloPatcher. Each installation has its own work directory
and receipt. The comparison job requires all eight receipts and checks the
guide, archive, baseline, and installed tree hashes for each game.

| Check | Responsibility |
| --- | --- |
| Plan requested coverage | Record the engine SHA and requested game and operation. |
| Tooling contracts | Run the Python CI tooling suite and Actionlint. |
| Rust lint and build gates | Check formatting, build the CLI, run the validator and shared-source checks, and run Linux and Windows Clippy for both feature sets. |
| Template install (K1/K2) | Run the four installations for that game. |
| Compare original guide outputs | Verify all expected receipts and compare output trees across routes and patchers. |
| PR installation gate | Fail if any required job was skipped, cancelled, or failed. |

Fork PRs run tooling and Rust checks only. Branch pushes no longer start
a duplicate check run. Use the workflow's manual `check` operation to
run those checks on a branch outside a PR, or `template` to run the
original guide on one or both games.

## Retail guides

Dispatch **Retail guide parity** (`fullrun.yml`) on a reviewed engine
revision. Both dispatch operations, `full` and `install`, acquire inputs,
build the chosen applications, install, and compare. The default covers both
games and both application routes. Choose `install_profile=exhaustive`
for release qualification including the selected movie variants.

The planner records exact engine and guide commits. The guide pin comes from
`.github/fullrun.json` unless `counterpart_sha` supplies another reviewed
40-character commit. Acquisition verifies archives once per game. The
production builder supplies the exact-head binaries. Each selected game and
application route runs OdyPatcher, HoloPatcher, and the mod-packaged installer
path, then the comparison and final gate require all requested results.
A template pass covers the original template guide. Retail coverage requires
the retail matrix, and parity against a manual control requires its baseline,
guide, selection, and output evidence.

Retail dispatch requires `ARTIFACT_SEAL_KEY` for sealed input bundles.
Archive acquisition can recover retained objects from the owning repository.
Set `FULLRUN_SELF_HOSTED_LABELS` to a JSON array containing `self-hosted`
and a dedicated retail runner label. Restrict the runner group to this workflow
on a reviewed branch. The workers read `clean-k1` and `clean-k2` from
`FULLRUN_LOCAL_BASE_GAME_ROOT` (default `/srv/modsync-ci`) and make disposable
lane copies. Game files stay on the runner.
The optional public
`DIAGNOSTICS_ENCRYPTION_RECIPIENT` or separate
`DIAGNOSTICS_ENCRYPTION_KEY` allows encrypted diagnostic retention.

### Installation profiles

The closed policy in `tools/modsync-ci/install_profiles.json` binds the exact guide bodies and all original K1 197 / K2 151 component definitions. Every profile retains those definitions, their fields and original order; selection changes do not truncate the guide.

| Profile | Selected scope |
| --- | --- |
| Minimal | Excludes the closed, measured optional environment/texture owners with at least 256 MiB of associated archive bytes, plus cinematic movie owners. Protects UCO and its patches, community/restoration patches, HR menus and known prerequisites; dependent selections follow the policy closure. |
| Full (retail default) | Includes normal guide mods; excludes only the massive cinematic movie owners. |
| Exhaustive | Includes every applicable documented mod and the selected movie variant. Mutually exclusive alternatives are not installed together. |

Exhaustive uses K1's reviewed rescaled cutscenes and K2's reviewed remastered cutscenes. The other movie variant remains defined and inactive. Verified baseline applicability can additionally exclude an incompatible helper, such as the K2 4GB patch on Aspyr. Windows-only guide context remains recorded. Profile exclusions and applicability are explicit in `install_profile` receipts, bound to the policy hash, guide hash, original inventory and admitted input hash. Any unexplained omission or missing selected input fails. The 256 MiB value describes reviewed policy data, not a runtime rule that silently drops newly large downloads.

Acquisition discovers the full guide before filtering: an archive is omitted only when every referencing component is excluded. Shared selected inputs, setup inputs and required compatibility inputs remain required. CLI file selection, explicit deselection and GUI selection carry the same scope through conversion, review and installation.

## Maintenance

Run the credential-free checks from the repository root.

```sh
python -m pip install pykotor==2.3.12 PyYAML==6.0.2
python -m unittest discover -s tools/modsync-ci -p 'test_*.py'
python3 tools/modsync-ci/ci_actionlint.py
```

Rust checks compile lib and bin targets only while the test freeze is active.
