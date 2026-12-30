# ModSync installation CI

## Pull requests

| Workflow | When it runs | What a pass tells you |
| --- | --- | --- |
| Build and lint ModSync (`rust-build.yml`) | Every PR or manual run | The locked Rust CLI builds, both feature sets pass Linux and Windows Clippy, and the validator and shared-source checks pass. |
| Test CI tooling (`ci-tooling.yml`) | Every PR or manual run | The Python CI helpers pass their test suite and Actionlint accepts the workflow files. |
| Install and compare template guides (`template-install.yml`) | Same-repository PRs or manual run | CLI and desktop installs on each selected original Odyssey template agree across OdyPatcher and HoloPatcher. |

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
`operation=template` with `game=both`, `k1`, or `k2`. This runs the same
template comparison as the PR check. It installs the pinned `kq-cli` through
Cargo with `--locked`, generates each selected game root on a GitHub-hosted
runner, and compares all four app and patcher combinations per game. It needs
no SteamCMD, retail game files, or dedicated retail runner. The retail profile,
guide revision, and application mode inputs apply to `full` and `install`.

### Where the generated roots can substitute for retail inputs

Sky Study provides both Odyssey editions with original data. Use it to
exercise installer operations that can point at an original archive, table,
module, or file. A template pass proves the operations and backends in the
template guide against those inputs.

The generator pinned by [ModSync.rs PR #55](https://github.com/kolto-labs/ModSync.rs/pull/55)
fills every inventoried capsule directory with original payloads. A direct
comparison of raw directories matched the case, name, and type ID of all
52,267 K1 members across 374 capsules and all 45,008 K2 members across 320
capsules. This includes lips, texture packs, and K1's root patch archive.
Both editions also retain their 25,836 and 18,439 projected KEY/BIF members.
The inventory gives a patcher the same archive and resource identities to
address. A retail patch can still depend on specific content inside the
original resource at that address.

The locked Cargo build also matched the exact relative paths for 15,303 of
15,317 files in the K1 projection and 18,482 of 18,497 in K2. Every matching
path has the same case for both directories and filenames. The remaining
projected paths are native binaries. The local K2 tree also held two
character exports outside the stock projection.

The full retail profiles impose additional prerequisites. The K1 widescreen
executable stages read `swkotor.exe` and check specific bytes. The K2
`steam-windows-source-3cfd-v1` preparation binding checks the SHA-256 of
`swkotor2.exe`. The generated roots have neither executable. Supplying
an alternate engine for Sky Study playability does not satisfy those
byte-level contracts.

With the initial generator pin, a read-only `kq ls --no-cache --loaded` inventory
found one module name in each generated root, `study`. The audited clean
retail baselines had 117 K1 and 82 K2 module names in their loaded resource
entries. Neither set intersected its generated counterpart. The counts
describe baseline inventories. Individual guide steps can also create
modules or other resources during installation.

The expanded [names-only fixture](https://github.com/kolto-labs/kotor-mcp/pull/91)
put original files at 15,296 of 15,317 K1 paths and 18,478 of 18,499 K2
paths in the audited layouts. A separate loaded-resource comparison matched
entries by resource name, type, source, and module. It matched 14,888 K1 and
18,047 K2 streamed resource keys, and zero keys within the retail module
scopes for either game. The generic streamed audio can exercise file
operations. Patching resources inside a stock module still requires
original substitutes for the specific archive members and their fields.

The loaded-resource inventory describes effective lookup. A separate
unfiltered inventory found 20,575 physical module RIM/ERF members in K1
and 12,035 in K2. This includes 117 K1 and 82 K2 module IFO records,
including the repeated `module.ifo` names. Use the physical inventory
when generating or comparing individual archives.

The first loose-resource preview
produced the following matches in fresh roots. The file counts use the
input projection for that run. These earlier capsule counts cover the
module directories only. Archive counts match the container path
and member name in an unfiltered `kq ls` inventory.

| Retail names present in the generated root | K1 | K2 |
| --- | ---: | ---: |
| Files at their expected paths | 15,303 / 15,317 | 18,482 / 18,497 |
| Physical RIM/ERF members | 20,575 / 20,575 | 12,035 / 12,035 |
| Physical KEY/BIF members | 25,836 / 25,836 | 18,439 / 18,439 |

The K1 inventory includes 124 layouts and 112 visibility tables. K2 has 86
layouts and 81 visibility tables. The fixture preserves room slots and VIS
observer names independently. It records 17 distinct missing geometry
dependencies in K1 that the projected LYT files reference. Generated VIS
observers have no edges, and room positions and geometry use original
fixture values.

The remaining 14 K1 and 15 K2 paths are retail executables or native
libraries. Both ModSync CLI patchers replaced an original K1 bitmap and
an original K2 RTF in separate lanes. They preserved the K1 path spelling
and lowercased the replaced K2 filename. The installed trees agreed
within each game, including path spelling.

The inventory establishes which paths and member names a guide can address. Each
step still depends on the fields, values, references, or executable
bytes it reads, as well as the state produced by preceding steps.

On each edition, the native CLI returned identical selection JSON on the
retail root and the generated root when passed the same bound guide and no
archive directory. It detected K1 and K2 Aspyr, respectively, and selected the
same 197 K1 and 151 K2 candidates in order. These are the candidates before
full-profile exclusions. The admitted profiles contain 195 K1 and 148 K2
owners. Their top-level instructions include 84 K1 and 75 K2 patcher calls.
Most input paths in those instructions refer to mod archives. Each patcher's
resource fields and values still need to be verified per component.

The retained manual full-profile controls for guide commit `67dc5fd8`
record 195 completed active K1 guide components and 148 completed active
K2 components. Comparing their baseline and final manifests found 23
modified stock files for K1 and nine for K2. The generated roots contain
22 and eight of those paths. The absent path in each game is its retail
executable. The manual manifests also record 6,393 K1 and 6,925 K2 new
paths. The path comparison describes what the fixtures can address.
Comparing resulting file contents against these controls requires
completed automated installs on the same retail baselines.

The local retail replay recorded an input-change failure before the first
install step. Across the two filesystems used by that sandbox, OverlayFS
reported two inode numbers for the same K1 `data` directory during one scan,
while its device, size, and timestamps matched. ModSync's input-change
guard stopped the run. Verify fresh native copies against the retained
baselines before replaying validation and installation. See the
[OverlayFS inode behavior](https://docs.kernel.org/filesystems/overlayfs.html#inode-properties).

For 2DA patches, the [shaped table fixture](https://github.com/kolto-labs/kotor-mcp/pull/106)
now supplies ordered column names and row labels with blank cells.
A survey of patch configurations in the cached ZIP archives found
100 K1 and 324 K2 direct row selections with matching table shapes.
One shared selector, row 10 and the `impactscript` column in
`spells.2da`, passed through both CLI patcher backends using original
fixture data. This checks column and row selection and preservation of
other cells. The [authored cell preview](https://github.com/kolto-labs/kotor-mcp/pull/108)
also exercises value lookup and two cross-table dependencies with original
data. Both patchers passed a row index from `heads.2da` to
`appearance.2da` in K1 and from `appearance.2da` to `portraits.2da`
in K2. Each guide dependency still needs its own authored inputs.

The [talk-table preview](https://github.com/kolto-labs/kotor-mcp/pull/113)
pads the original TLK to an inventoried entry count and can seed original
text at named indices. In both games, both patchers appended a string and
wrote its index into a 2DA field while preserving every existing entry.
This covers append positioning and token transfer. A guide that reads
a specific stock string or sound still needs authored content at the
corresponding index.

The [capsule preview](https://github.com/kolto-labs/kotor-mcp/pull/95)
writes original game data inside named RIMs. Both patchers used generated
RIM members to create a destination MOD and apply an edit in each game.
Use that route to exercise a patch that starts with a stock-named module
archive. An actual guide still needs the fields, references and assets that
its selected mods expect.

The [script fixture preview](https://github.com/kolto-labs/kotor-mcp/pull/110)
generates return-only NCS and comment-only NSS entries in those archives
and in KEY/BIF. In both games, both patchers replaced an NCS inside a
generated module archive while preserving every other member and game
file. This covers locating and replacing scripts. Source compilation
against stock declarations and retail script behavior require authored
inputs.

The [script interface preview](https://github.com/kolto-labs/kotor-mcp/pull/119)
provides original declarations for the three Odyssey actions used by Sky
Study. The resulting NCS matches a local retail-header control for the same
source. Both patchers also compiled an original `CompileList` input in
each game with byte-identical results. This covers scripts that use the
authoring fixture's actions. The full retail guides can depend on more
engine actions, includes, and original script behavior.

The [room layout preview](https://github.com/kolto-labs/kotor-mcp/pull/111)
preserves ordered room names across 105 K1 and 86 K2 LYT resources, with
original placements and indexed model and walkmesh substitutes. Both
patchers installed a replacement LYT/VIS pair in each edition and the
installed room references resolved. The fixtures use isolated rooms.
Retail door hooks, room transitions, and campaign behavior require
separate authoring.

The [module area preview](https://github.com/kolto-labs/kotor-mcp/pull/114)
preserves the ARE room order separately from the LYT room order. The
inventories differed in order for 46 K1 and 47 K2 areas that had the same
room names across the two resources. Both patchers updated two fields
of an indexed ARE room in each game. A separate archive containing the
same ARE name stayed byte-identical.

The [placed instance preview](https://github.com/kolto-labs/kotor-mcp/pull/115)
preserves the ordered creature, door, and placeable template references
from 117 K1 and 82 K2 GITs. All 11,305 references have a generated target
name in the module or BIF inventory. Both patchers verified indexed GIT
edits, including changing the second of two placeables with the same
template reference. The generated records use neutral positions and
empty door links. Stock placement and blueprint behavior still need
authored fixtures where a guide depends on them.

The [dialogue preview](https://github.com/kolto-labs/kotor-mcp/pull/116)
preserves the ordered node and link topology of 1,167 K1 and 1,159 K2
dialogues across BIF and module archives. ModSync exercised edits to an
entry delay, a child flag, and a reply condition through both patchers.
K2 also exercised a second action. The fixture provides original
placeholder lines and blank script references. It supplies the
structure for an indexed patch. Retail speech and dialogue logic
need separately authored fixtures.

The [KEY/BIF preview](https://github.com/kolto-labs/kotor-mcp/pull/100)
also indexes original 2DA data in the generated BIF. A changes file that
relied on the BIF alone returned `Could not locate resource to patch:
'portraits.2da'` in both patchers.
For the fixture guide, read the generated table with
`kq --no-cache -i ROOT cat portraits.2da --raw` and include those bytes
as `tslpatchdata/portraits.2da` in the patch archive. In both games, both
patchers then wrote the same edited table to Override and preserved the
generated KEY, BIF and all other game files.

In an isolated preparation probe, ModSync validated the bound K2 retail
recipe with the generated root mounted read-only and an empty archive
directory. The command returned `Missing K2 Steam executable` and every
game file kept its pre-run hash. This probe isolates the executable check.
Archive availability, selected patcher targets, and complete guide coverage
still need the retail run.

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
