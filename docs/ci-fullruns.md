# ModSync installation CI

## Pull requests

| Workflow | When it runs | What a pass tells you |
| --- | --- | --- |
| Build and lint ModSync (`rust-build.yml`) | Every PR or manual run | The locked Rust CLI builds, both feature sets pass Linux and Windows Clippy, and the validator and shared-source checks pass. |
| Test CI tooling (`ci-tooling.yml`) | Every PR or manual run | The Python CI helpers pass their test suite and Actionlint accepts the workflow files. |
| Install and compare template guides (`template-install.yml`) | Same-repository PRs, called from `fullrun.yml` (`workflow_call`), or manual run | CLI and desktop installs on each selected original Odyssey template agree across OdyPatcher and HoloPatcher. |

Each workflow checks out the exact PR head. Template installs use fresh roots
from the pinned `kq` revision. Every app and patcher combination has its own
receipt. The comparison checks the guide, archive, baseline, and installed
tree hashes for all four lanes per game. Manual runs can select one game.
Fork PRs run the build and tooling workflows.

The template workflow installs kq at a pinned commit and feeds it a
[game inventory](../tools/modsync-ci/fixture-layouts) for each edition.
It includes loose paths, archive member names, and structural information
such as table columns, layout room order, and dialogue link indices.
kq writes original payloads at those paths. The capsule inventory includes
lips, texture packs, module archives, the RIM directories, and the K1 root
patch archive. The workflow checks each projected data file, then runs
`kq install-layout` and compares the physical archive directories, including
empty capsules and the original casing of member names. Retail executables
and native libraries may be absent.
Each receipt binds the input inventory, observed archive inventory,
kq binary, and baseline tree by SHA-256.

The template guide exercises archive extraction, copy and move instructions,
an area edit inside the original `study` module, and a camera 2DA edit.
A generated module supplies room, instance, and dialogue lists with
original data so the same guide can edit specific indices and replace
an NCS member. It also compiles an original NSS source using the script
interface from a generated BIF and verifies its NCS action and argument.
The guide appends text to the talk table and uses that
string reference in a 2DA read from a generated BIF. It also supplies
the indexed global catalog to each patcher and checks that the new
variable lands after every projected row. A separate edit uses the last
projected `spells.2da` row from K1's global RIM or K2's KEY/BIF index.
The guide also replaces a kq-generated MP3 with a different original tone
in `streammusic` and compares the installed bytes with the archive's input.
The comparison requires every other file and module member to stay unchanged.

The fixture uses authored names and values for these patch targets.
Retail guides can depend on specific stock behavior or executable bytes.
The retail qualification workflow verifies those inputs separately.

## Run original templates from fullrun

Open **Run guide installation qualification** (`fullrun.yml`) and choose
`operation=template` with `game=both`, `k1`, or `k2`. This calls
`template-install.yml` via `workflow_call` and runs the same template
comparison as the PR check. It installs the pinned `kq-cli` through Cargo with
`--locked`, generates each selected game root on a GitHub-hosted runner, and
compares all four app and patcher combinations per game. It needs no SteamCMD,
retail game files, or dedicated retail runner. The optional
`stock_input_run_id` input is forwarded to `template-install.yml` for reviewed
full-stock template bundles; its admission gate pins exact `STOCK_CONSUMER` and
`STOCK_MANIFEST` digests (currently bound to consumer commit
`6a2857f9a5c81bcbf850335a8b33090265a407cf`) and fails closed on newer `main`
commits until a new reviewed bundle is generated and pinned. The retail
profile, guide revision, and application mode inputs apply to `full` and
`install`.

## Retail guides

Dispatch **Run guide installation qualification** (`fullrun.yml`) on a reviewed engine
revision. Both dispatch operations, `full` and `install`, acquire inputs,
build the chosen applications, install, and compare. The default covers both
games and both application routes. Choose `install_profile=exhaustive`
for release qualification including the selected movie variants.

Run **Build and lint ModSync** for Rust build checks and **Test CI tooling**
for the Python workflow tooling. The retail installation gate reports on
planning, binary production, archive acquisition, installation, and comparison.

The planner records exact engine and guide commits. The engine reads the
reviewed guide snapshot from `bodencrouch/mod-builds`. The SHA comes from
`.github/fullrun.json` unless `counterpart_sha` supplies another reviewed
40-character commit in that repository. Acquisition verifies archives once
per game. The production builder supplies the exact-head binaries. Each
selected game and application route runs OdyPatcher, HoloPatcher, and the
mod-packaged installer path. The comparison and final gate require all
requested results.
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
