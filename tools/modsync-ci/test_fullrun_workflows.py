"""Validate actual owned workflow graph and pins, not copies of YAML strings."""
import json
import contextlib
import io
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
import yaml
import fullrun_contract
import repo_identity
import template_install

ROOT = Path(__file__).resolve().parents[2]

class WorkflowGraph(unittest.TestCase):
    def test_structured_fixture_preserves_stock_directory_spelling(self):
        layout = {"files": ["Modules/001EBO.rim", "StreamMusic/example.mp3"]}
        template_install.overlay_fixture(layout, "k2")
        self.assertIn("StreamMusic/study_fixture_tone.mp3", layout["files"])
        self.assertIn("Modules/fixture_scope.mod", layout["files"])
        for key in ("capsule_members", "capsule_area_rooms", "capsule_git_instances", "capsule_dialogues"):
            self.assertIn("Modules/fixture_scope.mod", layout[key])

    def test_runtime_fixture_path_rejects_case_aliases(self):
        manifest = {"Modules/study.mod": "0" * 64}
        self.assertEqual(
            template_install.generated_fixture_path("modules/study.mod", manifest), "Modules/study.mod",
        )
        manifest["modules/study.mod"] = "1" * 64
        with self.assertRaisesRegex(ValueError, "expected exactly one generated fixture path"):
            template_install.generated_fixture_path("modules/study.mod", manifest)

    def test_template_exact_path_case_rejects_recased_data_and_allows_absent_native_binaries(self):
        layout = {"files": ["TexturePacks/example.erf", "swkotor.exe"]}
        kq, game = Path("kq"), Path("game")
        with self.assertRaisesRegex(ValueError, "incorrect case.*TexturePacks/example.erf"):
            template_install.verify_projected_inventory(
                kq, game, layout, {"texturepacks/example.erf": "0" * 64}, exact_path_case=True,
            )
        exported = mock.Mock(returncode=0, stdout=b"{}")
        with mock.patch.object(template_install.subprocess, "run", return_value=exported):
            digest = template_install.verify_projected_inventory(
                kq, game, layout, {"TexturePacks/example.erf": "0" * 64}, exact_path_case=True,
            )
        self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_template_inventory_requires_an_empty_capsule_directory(self):
        layout = {"files": ["lips/empty.mod"], "capsule_members": {"lips/empty.mod": []}}
        manifest = {"lips/empty.mod": "0" * 64}
        exported = mock.Mock(returncode=0, stdout=json.dumps(layout).encode())
        with mock.patch.object(template_install.subprocess, "run", return_value=exported):
            digest = template_install.verify_projected_inventory(Path("kq"), Path("game"), layout, manifest)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            exported.stdout = b'{"capsule_members": {}}'
            with self.assertRaisesRegex(ValueError, "Projected archive directories are missing.*lips/empty.mod"):
                template_install.verify_projected_inventory(Path("kq"), Path("game"), layout, manifest)

    def test_authored_inventory_adds_expectations_without_shadowing_stock(self):
        stock = "modules/base.rim"
        authored = "modules/study.mod"
        stock_member = f"{stock}/module.ifo"
        authored_member = f"{authored}/module.ifo"
        shape = {"gff_lists": {"/Root/Mod_Area_list": 1}}
        layout = {
            "files": [stock],
            "capsule_members": {stock: ["module.ifo"]},
            "resource_cardinalities": {stock_member: shape},
        }
        scenario = {
            "paths": [authored],
            "bif_members": {},
            "capsule_members": {authored: ["module.ifo"]},
            "resource_cardinalities": {authored_member: shape},
        }
        expected = template_install.expected_inventory_with_authored_base(layout, scenario)
        self.assertEqual(expected["files"], [stock, authored])
        self.assertEqual(set(expected["capsule_members"]), {stock, authored})
        self.assertEqual(set(expected["resource_cardinalities"]), {stock_member, authored_member})
        self.assertEqual(layout["files"], [stock])
        for field, conflict in (
            ("paths", [stock.upper()]),
            ("capsule_members", {stock.upper(): ["module.ifo"]}),
            ("resource_cardinalities", {stock_member: shape}),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "conflicting"):
                template_install.expected_inventory_with_authored_base(
                    layout, {**scenario, field: conflict},
                )

    def test_authored_study_camera_uses_stock_table_row_index(self):
        atrium = "Modules/study.mod/atrium.are"
        authored = {
            "paths": ["Modules/study.mod"],
            "bif_members": {},
            "capsule_members": {"Modules/study.mod": ["atrium.are"]},
            "resource_cardinalities": {
                atrium: {"gff_fields": {"/Root/CameraStyle": {"type": "Int", "value": 0}}},
            },
        }
        for labels, index in (([], 0), (["2", "5", "1"], 2), (["2"], 1)):
            with self.subTest(labels=labels):
                layout = {"files": [], "resource_cardinalities": {}, "bif_table_shapes": {
                    "camerastyle.2da": {"row_labels": labels},
                }}
                expected = template_install.expected_inventory_with_authored_base(layout, authored)
                fields = expected["resource_cardinalities"][atrium]["gff_fields"]
                self.assertEqual(fields["/Root/CameraStyle"], {"type": "Int", "value": index})
        self.assertEqual(authored["resource_cardinalities"][atrium]["gff_fields"]["/Root/CameraStyle"]["value"], 0)

    def test_template_exact_inventory_rejects_extra_paths_and_duplicate_members(self):
        capsule = "modules/control.mod"
        member = "module.ifo"
        layout = {
            "files": [capsule, "swkotor.exe"],
            "capsule_members": {capsule: [member]},
            "resource_cardinalities": {},
        }
        manifest = {capsule: "0" * 64}
        exported = mock.Mock(returncode=0)
        cases = (
            ("unexpected files", {**manifest, "override/extra.2da": "1" * 64}, layout),
            ("unexpected files.*swkotor.exe", {**manifest, "swkotor.exe": "1" * 64}, layout),
            ("unexpected archives", manifest, {
                **layout, "capsule_members": {capsule: [member], "modules/extra.mod": []},
            }),
            ("archive inventory differs", manifest, {
                **layout, "capsule_members": {capsule: [member, member]},
            }),
        )
        with mock.patch.object(template_install.subprocess, "run", return_value=exported):
            exported.stdout = json.dumps(layout).encode()
            digest = template_install.verify_projected_inventory(
                Path("kq"), Path("game"), layout, manifest, exact_inventory=True,
            )
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            for message, files, captured in cases:
                with self.subTest(message=message):
                    exported.stdout = json.dumps(captured).encode()
                    with self.assertRaisesRegex(ValueError, message):
                        template_install.verify_projected_inventory(
                            Path("kq"), Path("game"), layout, files, exact_inventory=True,
                        )

    def test_exact_inventory_requires_shapes_instead_of_allowing_unverified_fixtures(self):
        fixture = "modules/study.mod/module.ifo"
        shape = {"gff_lists": {"/Root/Mod_Area_list": 1}}
        layout = {"files": [], "resource_cardinalities": {}}
        inventory = {"resource_cardinalities": {fixture: shape}}
        exported = mock.Mock(returncode=0, stdout=json.dumps(inventory).encode())
        with mock.patch.object(template_install.subprocess, "run", return_value=exported):
            with self.assertRaisesRegex(ValueError, "extra:.*study.mod/module.ifo"):
                template_install.verify_projected_inventory(
                    Path("kq"), Path("game"), layout, {},
                    exact_inventory=True, fixture_resource_paths=frozenset({fixture}),
                )
            layout["resource_cardinalities"][fixture] = shape
            template_install.verify_projected_inventory(Path("kq"), Path("game"), layout, {}, exact_inventory=True)
            exported.stdout = b'{"resource_cardinalities": {}}'
            with self.assertRaisesRegex(ValueError, "Missing:.*study.mod/module.ifo"):
                template_install.verify_projected_inventory(Path("kq"), Path("game"), layout, {}, exact_inventory=True)

    def test_template_inventory_requires_exact_resource_cardinalities(self):
        layout = {
            "files": [],
            "resource_cardinalities": {
                "modules/study.mod/module.ifo": {
                    "gff_lists": {"/Root/FileList": 3},
                    "gff_fields": {"/Root/FileN": {"type": "Int", "value": 3}},
                },
            },
        }
        manifest = {}
        exported = mock.Mock(returncode=0)
        exported.stdout = json.dumps({
            "capsule_members": {},
            "bif_members": {},
            "resource_cardinalities": layout["resource_cardinalities"],
        }).encode()
        with mock.patch.object(template_install.subprocess, "run", return_value=exported):
            digest = template_install.verify_projected_inventory(Path("kq"), Path("game"), layout, manifest)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            exported.stdout = json.dumps({
                "capsule_members": {},
                "bif_members": {},
                "resource_cardinalities": {},
            }).encode()
            with self.assertRaisesRegex(ValueError, "resource cardinalities differ.*Missing"):
                template_install.verify_projected_inventory(Path("kq"), Path("game"), layout, manifest)

    def test_template_inventory_rejects_missing_resource_cardinality_export(self):
        layout = {"files": [], "resource_cardinalities": {"module.ifo": {"gff_lists": {}}}}
        exported = mock.Mock(
            returncode=0,
            stdout=json.dumps({"capsule_members": {}, "bif_members": {}}).encode(),
        )
        with mock.patch.object(template_install.subprocess, "run", return_value=exported):
            with self.assertRaisesRegex(ValueError, "did not export projected resource cardinalities"):
                template_install.verify_projected_inventory(Path("kq"), Path("game"), layout, {})

    def test_template_inventory_accepts_only_named_fixture_cardinalities(self):
        stock = "data/Dialogs.bif/000_medstation.dlg"
        fixture = "Modules/study.mod/module.ifo"
        layout = {"files": [], "resource_cardinalities": {
            stock: {"gff_lists": {"/Root/EntryList": 13}},
        }}
        observed = {
            **layout["resource_cardinalities"],
            fixture: {"gff_lists": {"/Root/Mod_Area_list": 1}},
        }
        exported = mock.Mock(returncode=0)
        with mock.patch.object(template_install.subprocess, "run", return_value=exported):
            def verify(fixture_paths=frozenset()):
                exported.stdout = json.dumps({"resource_cardinalities": observed}).encode()
                return template_install.verify_projected_inventory(
                    Path("kq"), Path("game"), layout, {}, fixture_resource_paths=fixture_paths,
                )

            with self.assertRaisesRegex(ValueError, "extra:.*study.mod/module.ifo"):
                verify()
            allowed = frozenset({fixture})
            digest = verify(allowed)
            observed[fixture] = {"gff_lists": {"/Root/Mod_Area_list": 2}}
            self.assertNotEqual(verify(allowed), digest)
            observed["Override/undeclared.gui"] = {"gff_lists": {}}
            with self.assertRaisesRegex(ValueError, "extra:.*undeclared.gui"):
                verify(allowed)
            del observed["Override/undeclared.gui"]
            observed[stock] = {"gff_lists": {"/Root/EntryList": 12}}
            with self.assertRaisesRegex(ValueError, "changed:.*000_medstation.dlg"):
                verify(allowed | {stock})

    def test_workflow_entry_points(self):
        files = {path.name for path in (ROOT / ".github/workflows").iterdir() if path.is_file()}
        self.assertEqual(files, {"template-install.yml", "rust-build.yml", "ci-tooling.yml", "fullrun.yml", "production-build.yml", "pages.yml", "release.yml"})

    def test_every_local_workflow_action_and_python_entrypoint_exists(self):
        for path in (ROOT / ".github/workflows").glob("*.yml"):
            document = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
            for job in document.get("jobs", {}).values():
                uses = job.get("uses", "")
                if uses:
                    self.assertTrue(uses.startswith("./.github/workflows/"), "CI runtime must remain repository owned")
                    self.assertTrue((ROOT / uses[2:]).is_file(), (path.name, uses))
                for step in job.get("steps", []):
                    action = step.get("uses", "")
                    if action.startswith("./"):
                        self.assertTrue((ROOT / action[2:] / "action.yml").is_file())
                    for tool in re.findall(r"tools/modsync-ci/[A-Za-z0-9_-]+\.py", step.get("run", "")):
                        self.assertTrue((ROOT / tool).is_file(), tool)
    def test_every_installation_plan_runs_and_requires_the_patcher_comparison(self):
        # A single-route dispatch still runs all three backends, so it must still be
        # compared against the packaged lane rather than pass as "unverified".
        main = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        comparison = main["jobs"]["comparison"]
        self.assertNotIn("modes", comparison["if"])
        compare_step = next(s for s in comparison["steps"] if "MODES" in s.get("env", {}))
        self.assertEqual(compare_step["env"]["MODES"], "${{ join(fromJSON(needs.plan.outputs.modes), ',') }}")
        required = main["jobs"]["result"]["steps"][1]["env"]["REQUIRE_COMPARISON"]
        self.assertNotIn("modes", required)
        self.assertIn("install", required)

    def test_matrix_has_no_fail_fast_and_honest_final_collector(self):
        main = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(main["jobs"]["install"]["strategy"]["fail-fast"], "false")
        self.assertEqual(main["jobs"]["install"]["strategy"]["matrix"]["patcher_backend"],
                         ["ody-patcher", "holo-patcher", "mod-packaged"])
        self.assertEqual(main["jobs"]["comparison"]["strategy"]["fail-fast"], "false")
        gate = main["jobs"]["result"]
        self.assertIn("always()", gate["if"])
        self.assertEqual(set(gate["needs"]), {
            "plan", "production", "acquire", "install", "comparison",
        })
        collector = next(step for step in gate["steps"] if "NEEDS_JSON" in step.get("env", {}))
        self.assertIn("REQUIRE_COMPARISON", collector["env"])
        self.assertIn("REQUIRE_PRODUCTION", collector["env"])
        self.assertIn("REQUIRE_ACQUIRE", collector["env"])
        self.assertEqual(set(main["jobs"]), {*gate["needs"], "result", "template"})
        self.assertNotIn("REQUIRE_LINT", collector["env"])
        producer = main["jobs"]["production"]
        self.assertEqual(producer["uses"], "./.github/workflows/production-build.yml")
        self.assertEqual(producer["with"]["modes"], "${{ needs.plan.outputs.modes }}")
        self.assertIn("!= 'quick'", producer["if"])
        self.assertIn("production", main["jobs"]["install"]["needs"])
        self.assertIn("acquire", main["jobs"]["install"]["needs"])
    def test_install_admits_skipped_producers_but_not_cancelled_or_invalid_plans(self):
        main = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        expression = main["jobs"]["install"]["if"][3:-2].strip()
        for operation, plan, production, acquire, cancelled, expected in (
                ("install", "success", "success", "success", False, True),
                ("full", "success", "success", "success", False, True),
                ("check", "success", "success", "success", False, False),
                ("install", "failure", "success", "success", False, False),
                ("install", "success", "failure", "success", False, False),
                ("install", "success", "skipped", "success", False, False),
                ("install", "success", "success", "failure", False, False),
                ("install", "success", "success", "skipped", False, False),
                ("install", "success", "success", "success", True, False)):
            value = expression.replace("needs.plan.outputs.operation", repr(operation)).replace("needs.plan.result", repr(plan))
            value = value.replace("needs.production.result", repr(production)).replace("needs.acquire.result", repr(acquire))
            for name, result in (("success",False),("failure",False),("cancelled",cancelled)):
                value = value.replace(name+"()", repr(result))
            value = value.replace("&&", " and ").replace("||", " or ").replace("!", " not ")
            self.assertEqual(eval(value, {"__builtins__": {}}), expected)
    def test_acquire_runs_once_per_game_before_install_with_headroom(self):
        main = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        acquire = main["jobs"]["acquire"]
        self.assertEqual(acquire["needs"], ["plan"])
        self.assertEqual(acquire["strategy"]["fail-fast"], "false")
        self.assertEqual(acquire["strategy"]["matrix"], {"game": "${{ fromJSON(needs.plan.outputs.games) }}"})
        self.assertGreaterEqual(int(acquire["timeout-minutes"]), 120)
        acquire_expr = acquire["if"][3:-2].strip()
        for operation, plan, cancelled, expected in (
                ("install", "success", False, True),
                ("full", "success", False, True),
                ("check", "success", False, False),
                ("full", "failure", False, False),
                ("full", "success", True, False)):
            value = acquire_expr.replace("needs.plan.outputs.operation", repr(operation)).replace("needs.plan.result", repr(plan))
            for name, result in (("success", False), ("failure", False), ("cancelled", cancelled)):
                value = value.replace(name + "()", repr(result))
            value = value.replace("&&", " and ").replace("||", " or ").replace("!", " not ")
            self.assertEqual(eval(value, {"__builtins__": {}}), expected)
        acquire_step = next(s for s in acquire["steps"] if s.get("id") == "acquisition")
        self.assertIn("fullrun_stage.py acquire", acquire_step["run"])
        self.assertIn("--bundle-out", acquire_step["run"])
        upload_step = next(s for s in acquire["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
        self.assertEqual(upload_step["with"]["name"], "acquired-inputs-${{ matrix.game }}-${{ github.run_id }}")
        self.assertTrue(upload_step["with"].get("overwrite"))

        install = main["jobs"]["install"]
        self.assertGreaterEqual(int(install["timeout-minutes"]), 180)
        download_step = next(s for s in install["steps"] if s.get("uses", "").startswith("actions/download-artifact@"))
        self.assertEqual(download_step["with"]["name"], "acquired-inputs-${{ matrix.game }}-${{ github.run_id }}")
        install_step = next(s for s in install["steps"] if s.get("id") == "installation")
        self.assertIn("--acquired-bundle", install_step["run"])
    def test_pins_are_valid_and_variants_bind_their_own_subject(self):
        config = json.loads((ROOT / ".github/fullrun.json").read_text())
        self.assertRegex(config["counterpart_sha"], r"^[0-9a-f]{40}$")
        self.assertIn(config["role"], ("engine", "guides"))
        self.assertEqual(config["engine_repo_name"], "ModSync.rs")
        self.assertEqual(config["guide_repo_name"], "mod-builds")
        planned = fullrun_contract.plan(config, "example-org/ModSync.rs", "a" * 40)
        self.assertEqual(planned["engine_repository"], "example-org/ModSync.rs")
        self.assertEqual(planned["guide_repository"], "bodencrouch/mod-builds")
        self.assertEqual(planned["guide_sha"], config["counterpart_sha"])
        workflow = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        for job in ("acquire", "install"):
            checkout = next(step for step in workflow["jobs"][job]["steps"]
                            if step.get("name") == "Checkout admitted guides")
            self.assertEqual(checkout["with"]["repository"], "${{ needs.plan.outputs.guide_repository }}")
            self.assertEqual(checkout["with"]["ref"], "${{ needs.plan.outputs.guide_sha }}")
    def test_template_plan_binds_pr_and_manual_heads(self):
        main = yaml.load((ROOT / ".github/workflows/template-install.yml").read_text(), Loader=yaml.BaseLoader)
        step = next(s for s in main["jobs"]["plan"]["steps"] if s.get("id") == "request")
        defaults = json.loads(main["env"]["FULLRUN_DEFAULTS"])
        self.assertEqual(defaults["pull_request"], "full")
        self.assertEqual(defaults["workflow_dispatch"], "full")
        template = main["jobs"]["template_install"]
        self.assertEqual(template["needs"], "plan")
        self.assertEqual(template["if"], "needs.plan.outputs.operation == 'template'")
        self.assertEqual(template["strategy"]["matrix"]["game"], "${{ fromJSON(needs.plan.outputs.games) }}")
        self.assertRegex(
            template["env"]["KQ_REV"],
            r"^\$\{\{ inputs\.stock_input_run_id && '[0-9a-f]{40}' \|\| '[0-9a-f]{40}' \}\}$",
        )
        self.assertEqual(template["env"]["STOCK_INPUT_RUN_ID"], "${{ inputs.stock_input_run_id }}")
        self.assertEqual(main["jobs"]["template_comparison"]["needs"], ["plan", "template_install"])
        for event, head_repo, requested, base, expected, profile in (
                ("pull_request", None, "", "feature", "template", "full"),
                ("pull_request", None, "", "main", "template", "full"),
                ("pull_request", None, "", "release/v1", "template", "full"),
                ("workflow_dispatch", None, "", "feature", "template", "full"),
                ("workflow_dispatch", None, "template", "feature", "template", "full")):
            repository = repo_identity.resolve_engine_repository()
            pr_repo = repository if head_repo is None else head_repo
            context = {"github.event_name": event, "github.repository": repository,
                       "github.event.pull_request.head.repo.full_name": pr_repo,
                       "inputs.operation": requested,
                       "inputs.install_profile": "",
                       "inputs.counterpart_sha": "", "inputs.game": "", "inputs.mode": ""}
            env = {"FULLRUN_DEFAULTS": json.dumps(defaults)}
            for key, expression in step["env"].items():
                if not expression.startswith("${{"):
                    env[key] = expression
                    continue
                value = re.sub(r"\b(?:github|inputs|secrets)(?:\.[A-Za-z_]+)+",
                               lambda match: repr(context[match[0]]), expression[3:-2])
                value = re.sub(r"\bfalse\b", "False", value).replace("&&", " and ").replace("||", " or ")
                result = eval(value, {"__builtins__": {}})
                env[key] = str(result).lower() if type(result) is bool else result
            with self.subTest(event=event, head_repo=pr_repo, operation=requested, base=base), tempfile.TemporaryDirectory() as root:
                payload = Path(root) / "event.json"
                payload.write_text(json.dumps({"pull_request": {"head": {"sha": "b" * 40,
                    "ref": "feature", "repo": {"full_name": pr_repo}}, "base": {"ref": base}}}
                    if event == "pull_request" else {}))
                env.update(GITHUB_REPOSITORY=repository, GITHUB_SHA="a" * 40,
                           GITHUB_EVENT_NAME=event, GITHUB_EVENT_PATH=str(payload),
                           GITHUB_OUTPUT=str(Path(root) / "outputs"))
                output = Path(root) / "plan.json"
                with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(fullrun_contract.main(["plan", "--config", str(ROOT / ".github/fullrun.json"),
                                                           "--output", str(output)]), 0)
                plan = json.loads(output.read_text())
                self.assertEqual((plan["operation"], plan["install_profile"]), (expected, profile))
                self.assertEqual(plan["engine_sha"], ("b" if event == "pull_request" else "a") * 40)
                if expected == "template":
                    self.assertEqual(plan["claim"], "original-template-installation")
                    self.assertEqual(plan["modes"], ["cli", "gui"])
                self.assertFalse(plan["release_candidate"])
                for key in ("ARTIFACT_SEAL_KEY", "DIAGNOSTICS_ENCRYPTION_KEY"):
                    self.assertNotIn(key, env, "planning must not gate independent stages on private keys")

    def test_release_policy_cannot_be_downgraded_and_forks_cannot_acquire(self):
        config = json.loads((ROOT / ".github/fullrun.json").read_text())
        for pull in ({"head": {"ref": "release/v1"}}, {"labels": [{"name": "release-candidate"}]}):
            policy = fullrun_contract.workflow_policy("pull_request", {"pull_request": pull},
                                                     requested_profile="minimal")
            self.assertEqual(policy["install_profile"], "exhaustive")
            self.assertTrue(policy["release_candidate"])
        with self.assertRaises(ValueError):
            fullrun_contract.plan(config, repo_identity.resolve_engine_repository(), "a" * 40, operation="full",
                                  event="pull_request", trusted_pull_request=False)

    def test_pr_ci_excludes_retail_jobs_and_duplicate_pushes(self):
        expected_jobs = {
            "rust-build.yml": {"lint", "tauri"},
            "ci-tooling.yml": {"toolkit"},
            "template-install.yml": {"plan", "template_install", "template_comparison"},
        }
        for file, jobs in expected_jobs.items():
            with self.subTest(workflow=file):
                ci = yaml.load((ROOT / ".github/workflows" / file).read_text(), Loader=yaml.BaseLoader)
                events = {"pull_request", "workflow_dispatch"}
                if file == "template-install.yml":
                    events.add("workflow_call")
                self.assertEqual(set(ci["on"]), events)
                self.assertEqual(set(ci["jobs"]), jobs)
                self.assertEqual(ci["concurrency"]["cancel-in-progress"], "true")
        retail = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(retail["on"]), {"workflow_dispatch"})
        self.assertEqual(retail["on"]["workflow_dispatch"]["inputs"]["mode"]["default"], "both")
        self.assertEqual(retail["on"]["workflow_dispatch"]["inputs"]["operation"]["options"], ["full", "install", "template"])

    def test_fullrun_template_dispatch_reuses_the_asset_free_matrix(self):
        workflow = ROOT / ".github/workflows"
        fullrun = yaml.load((workflow / "fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        template = yaml.load((workflow / "template-install.yml").read_text(), Loader=yaml.BaseLoader)
        jobs = fullrun["jobs"]
        self.assertEqual(set(jobs), {"template", "plan", "production", "acquire", "install", "comparison", "result"})
        self.assertEqual(jobs["template"]["if"], "inputs.operation == 'template'")
        self.assertEqual(jobs["template"]["uses"], "./.github/workflows/template-install.yml")
        self.assertEqual(jobs["template"]["with"], {
            "game": "${{ inputs.game }}",
            "stock_input_run_id": "${{ inputs.stock_input_run_id }}",
        })
        for workflow_inputs in (
                fullrun["on"]["workflow_dispatch"]["inputs"],
                template["on"]["workflow_dispatch"]["inputs"],
                template["on"]["workflow_call"]["inputs"]):
            stock_input = workflow_inputs["stock_input_run_id"]
            self.assertEqual(stock_input["type"], "string")
            self.assertEqual(stock_input["required"], "false")
        self.assertNotIn("secrets", jobs["template"])
        self.assertEqual(template["on"]["workflow_call"]["inputs"]["game"]["default"], "both")
        self.assertEqual(jobs["plan"]["if"], "inputs.operation != 'template'")
        self.assertEqual(jobs["result"]["if"], "${{ always() && inputs.operation != 'template' }}")
        install = template["jobs"]["template_install"]
        command = next(step["run"] for step in install["steps"]
                       if step.get("name") == "Install the pinned Odyssey template generator")
        self.assertIn('CARGO_TARGET_DIR="$RUNNER_TEMP/kq-target-$KQ_REV"', command)
        self.assertIn('cargo install --git https://github.com/kolto-labs/kotor-mcp', command)
        self.assertIn('--rev "$KQ_REV" --locked', command)
        self.assertNotRegex(yaml.dump(template), r"(?i)steamcmd|steam_game\.py|FULLRUN_SELF_HOSTED_LABELS")

    def test_workflows_have_no_caching_or_p2p_references(self):
        banned = re.compile(
            "|".join([
                "actions/" + "cache",
                "MOD_" + "CACHE_",
                "CACHE_ENCRYPTION_" + "KEY",
                r"\bp2p\b",
                r"\bi2p\b",
                r"\btorrent\b",
                r"\bseeder\b",
            ])
        )
        for path in (ROOT / ".github/workflows").glob("*.yml"):
            text = path.read_text()
            self.assertNotRegex(text, banned)

    def test_no_workflow_call_secret_is_marked_required(self):
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            document = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
            secrets = document.get("on", {}).get("workflow_call", {}).get("secrets", {})
            for name, cfg in secrets.items():
                self.assertEqual(cfg.get("required"), "false", (path.name, name, cfg))

    def test_install_stage_checks_its_credentials_before_materialization(self):
        document = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        checkout, gate = document["jobs"]["install"]["steps"][:2]
        self.assertTrue(checkout["uses"].startswith("actions/checkout@"))
        self.assertEqual(gate["run"], "python tools/modsync-ci/fullrun_contract.py check-credentials --stage install")
        self.assertEqual(gate["env"], {
            "ARTIFACT_SEAL_KEY": "${{ secrets.ARTIFACT_SEAL_KEY }}",
            "DIAGNOSTICS_ENCRYPTION_KEY": "${{ secrets.DIAGNOSTICS_ENCRYPTION_KEY }}",
            "DIAGNOSTICS_ENCRYPTION_RECIPIENT": "${{ vars.DIAGNOSTICS_ENCRYPTION_RECIPIENT || secrets.DIAGNOSTICS_ENCRYPTION_RECIPIENT }}",
        })
    def test_synthetic_cli_and_gui_workflows_are_removed(self):
        for path in (ROOT / ".github/workflows").glob("synthetic-*.yml"):
            self.assertFalse(path.name.startswith(("synthetic-full-cli-", "synthetic-gui-")), path.name)
    def test_retail_game_stays_on_the_trusted_install_runner(self):
        doc = yaml.load((ROOT / ".github/workflows/fullrun.yml").read_text(), Loader=yaml.BaseLoader)
        install = doc["jobs"]["install"]
        self.assertEqual(install["runs-on"], "${{ fromJSON(needs.plan.outputs.install_runs_on) }}")
        seed = next(step for step in install["steps"] if step.get("id") == "seed")
        self.assertIn('clean_dir="$base_root/clean-$GAME"', seed["run"])
        self.assertIn("inventory --game", seed["run"])
        self.assertNotRegex(yaml.dump(doc), r"steam_game\.py|base-game-input|base-game\.seal")
    def test_production_build_is_dynamic_and_release_supports_publish_toggle(self):
        prod = yaml.load((ROOT / ".github/workflows/production-build.yml").read_text(), Loader=yaml.BaseLoader)
        prod_if = prod["jobs"]["production"]["if"]
        self.assertNotIn("bodencrouch", prod_if)
        self.assertIn("github.repository", prod_if)
        release = yaml.load((ROOT / ".github/workflows/release.yml").read_text(), Loader=yaml.BaseLoader)
        publish_input = release["on"]["workflow_dispatch"]["inputs"]["publish"]
        self.assertEqual(publish_input["default"], "true")
        self.assertIn("matrix", release["jobs"]["package"]["strategy"])
        self.assertIn("needs.prepare.outputs.publish == 'true'", release["jobs"]["github-release"]["if"])
        self.assertIn("needs.prepare.outputs.publish == 'true'", release["jobs"]["nexus"]["if"])
    def test_evidence_upload_requires_a_successful_new_seal_or_skips_when_unconfigured(self):
        action = yaml.load((ROOT / ".github/actions/retain-fullrun-evidence/action.yml").read_text(), Loader=yaml.BaseLoader)
        seal, upload = action["runs"]["steps"]
        self.assertEqual(seal["id"], "seal")
        self.assertIn("mktemp -d", seal["run"])
        self.assertIn("retained=false", seal["run"])
        self.assertIn("steps.seal.outcome == 'success'", upload["if"])
        self.assertIn("steps.seal.outputs.retained == 'true'", upload["if"])
        self.assertEqual(upload["with"]["path"], "${{ steps.seal.outputs.path }}")
    def test_no_test_target_compilation_was_added_to_fullrun_workflows(self):
        for name in ("template-install.yml", "rust-build.yml", "ci-tooling.yml", "fullrun.yml", "production-build.yml"):
            path = ROOT / ".github/workflows" / name
            text = path.read_text()
            self.assertNotRegex(text, r"cargo(?: \+\S+)? (?:test|nextest)\b|--all-targets")

    def test_lint_omits_unused_gui_debug_build_and_keeps_validator_and_clippy_gates(self):
        main = yaml.load((ROOT / ".github/workflows/rust-build.yml").read_text(), Loader=yaml.BaseLoader)
        runs = [step.get("run", "").strip() for step in main["jobs"]["lint"]["steps"] if "run" in step]
        self.assertIn("cargo build --locked --no-default-features --lib --bin modsync", runs)
        self.assertNotIn("cargo build --locked --lib --bin modsync", runs)
        clippy_runs = [r for r in runs if r.startswith("cargo clippy ")]
        self.assertEqual(len(clippy_runs), 4)

if __name__ == "__main__":
    unittest.main()
