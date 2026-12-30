from pathlib import Path
import os
import stat
import tempfile
import types
import unittest
from unittest import mock

import cache
import ci_runtime_helpers
import gui_rust
import ports


class ExecuteRunnerHelperTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name).resolve(strict=True)
        self.game_dir = self.root / "game"
        self.archives = self.root / "archives"
        self.request_dir = self.root / "runner-req"
        self.wine_prefix = self.request_dir / "wine-prefix"
        self.bin_dir = self.root / "bin"
        for directory in (self.game_dir, self.archives, self.request_dir, self.wine_prefix, self.bin_dir):
            directory.mkdir()
        self.bins = {}
        for name in ("Xvfb", "wine", "wineserver"):
            exe = self.bin_dir / name
            exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            exe.chmod(0o755)
            self.bins[name] = exe

    def tearDown(self):
        self.tempdir.cleanup()

    def _runner_args(self, **overrides):
        values = {
            "game_dir": self.game_dir,
            "archives": self.archives,
            "execute_request_dir": self.request_dir,
            "execute_xvfb": self.bins["Xvfb"],
            "execute_wine": self.bins["wine"],
            "execute_wineserver": self.bins["wineserver"],
            "execute_wine_prefix": self.wine_prefix,
        }
        values.update(overrides)
        return types.SimpleNamespace(**values)

    def test_validate_returns_empty_when_no_runner_paths_supplied(self):
        args = types.SimpleNamespace(game_dir=self.game_dir, archives=self.archives)
        self.assertEqual(ci_runtime_helpers.validate_execute_runner_arguments(args), [])
        self.assertEqual(gui_rust.execute_runner_arguments(args), [])
        self.assertEqual(ports.gui_diag_runner_arguments(args), [])

    def test_validate_accepts_valid_five_paths(self):
        args = self._runner_args()
        expected = [
            "--execute-request-dir", str(self.request_dir),
            "--execute-xvfb", str(self.bins["Xvfb"]),
            "--execute-wine", str(self.bins["wine"]),
            "--execute-wineserver", str(self.bins["wineserver"]),
            "--execute-wine-prefix", str(self.wine_prefix),
        ]
        self.assertEqual(ci_runtime_helpers.validate_execute_runner_arguments(args), expected)
        self.assertEqual(gui_rust.execute_runner_arguments(args), expected)
        self.assertEqual(ports.gui_diag_runner_arguments(args), expected)

    def test_validate_rejects_partial_symlink_nonexec_prefix_and_overlap(self):
        partial = self._runner_args(execute_wine=None)
        with self.assertRaisesRegex(gui_rust.Blocked, "execute_runner_requires_all_five_paths"):
            gui_rust.execute_runner_arguments(partial)
        with self.assertRaisesRegex(ports.Blocked, "execute_runner_requires_all_five_paths"):
            ports.gui_diag_runner_arguments(partial)

        link = self.bin_dir / "wine-link"
        link.symlink_to(self.bins["wine"])
        with self.assertRaisesRegex(ValueError, "execute_runner_symlink_or_noncanonical_path_execute_wine"):
            ci_runtime_helpers.validate_execute_runner_arguments(self._runner_args(execute_wine=link))

        not_exec = self.bin_dir / "not-exec"
        not_exec.write_text("data", encoding="utf-8")
        not_exec.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "execute_runner_executable_required_execute_wine"):
            ci_runtime_helpers.validate_execute_runner_arguments(self._runner_args(execute_wine=not_exec))

        with self.assertRaisesRegex(ValueError, "execute_runner_directory_required_execute_wine_prefix"):
            ci_runtime_helpers.validate_execute_runner_arguments(self._runner_args(execute_wine_prefix=not_exec))

        outside = self.root / "outside-prefix"
        outside.mkdir()
        with self.assertRaisesRegex(ValueError, "execute_wine_prefix_must_be_proper_child_of_request_directory"):
            ci_runtime_helpers.validate_execute_runner_arguments(self._runner_args(execute_wine_prefix=outside))
        with self.assertRaisesRegex(ValueError, "execute_wine_prefix_must_be_proper_child_of_request_directory"):
            ci_runtime_helpers.validate_execute_runner_arguments(self._runner_args(execute_wine_prefix=self.request_dir))

        overlap_req = self.game_dir / "req"
        overlap_prefix = overlap_req / "prefix"
        overlap_prefix.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "execute_runner_overlaps_game_or_archives_execute_request_dir"):
            ci_runtime_helpers.validate_execute_runner_arguments(
                self._runner_args(execute_request_dir=overlap_req, execute_wine_prefix=overlap_prefix)
            )

    def test_provision_skips_without_vendors_unless_forced(self):
        private = self.root / "private-skip"
        private.mkdir()
        report = {}
        result = ci_runtime_helpers.provision_execute_runner_arguments(
            private,
            [{"Guid": "g1"}],
            report,
            which=lambda name: str(self.bins[name]),
        )
        self.assertEqual(result, [])
        self.assertEqual(report, {})
        self.assertFalse((private / "windows-execute").exists())

    def test_provision_creates_private_prefix_and_records_report(self):
        private = self.root / "private-ok"
        private.mkdir()
        report = {}
        result = ci_runtime_helpers.provision_execute_runner_arguments(
            private,
            [{"Guid": "g1", "VendorInstallerBinding": {"kind": "exe"}}],
            report,
            which=lambda name: str(self.bins[name]),
        )
        expected_req = private / "windows-execute"
        expected_prefix = expected_req / "wine-prefix"
        self.assertEqual(
            result,
            [
                "--execute-request-dir", str(expected_req),
                "--execute-xvfb", str(self.bins["Xvfb"]),
                "--execute-wine", str(self.bins["wine"]),
                "--execute-wineserver", str(self.bins["wineserver"]),
                "--execute-wine-prefix", str(expected_prefix),
            ],
        )
        self.assertEqual(stat.S_IMODE(os.stat(expected_req).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(expected_prefix).st_mode), 0o700)
        self.assertEqual(
            report["windows_execute_runner"],
            {"backend": "Wine/Xvfb", "configured": True, "components": ["g1"]},
        )

    def test_provision_raises_when_required_program_missing_and_ports_delegates(self):
        private = self.root / "private-missing"
        private.mkdir()
        converted = self.root / "converted.toml"
        converted.write_text('[[thisMod]]\nGuid = "g1"\nVendorInstallerBinding = { kind = "exe" }\n', encoding="utf-8")
        with mock.patch.object(ports.shutil, "which", return_value=None):
            with self.assertRaisesRegex(ports.Blocked, "reviewed_vendor_requires_installed_wine_and_xvfb"):
                ports.execute_runner_arguments(private, converted, {})


class StripOcrPathPrefixTests(unittest.TestCase):
    def test_strips_unix_windows_and_modsync_prefixes_only(self):
        cases = [
            ("/tmp/work/override: K1 Community Patch", "K1 Community Patch"),
            ("C:\\mods\\pack: Texture Pack", "Texture Pack"),
            (".modsync: High Quality Blasters", "High Quality Blasters"),
            ("KOTOR: Community Patch", "KOTOR: Community Patch"),
            ("  /var/tmp/a:   Name  With   Spaces  ", "Name With Spaces"),
        ]
        for raw, expected in cases:
            self.assertEqual(ci_runtime_helpers.strip_ocr_path_prefix(raw), expected)
            self.assertEqual(gui_rust.strip_ocr_path_prefix(raw), expected)
            self.assertEqual(ports.strip_ocr_path_prefix(raw), expected)


class ArchiveNamingHelperTests(unittest.TestCase):
    def test_is_safe_archive_name_matches_ports_contract(self):
        for valid in ("mod.zip", "My Mod (v1.2).7z", "a" * 255):
            self.assertTrue(ci_runtime_helpers.is_safe_archive_name(valid))
            self.assertTrue(ports.safe_archive_name(valid))
        for invalid in (None, "", ".", "..", " leading.zip", "trailing.zip ", "dir/mod.zip", "dir\\mod.zip", "bad\x00.zip", "a" * 256):
            self.assertFalse(ci_runtime_helpers.is_safe_archive_name(invalid))
            self.assertFalse(ports.safe_archive_name(invalid))

    def test_sanitize_archive_name_matches_cache_contract(self):
        self.assertEqual(ci_runtime_helpers.sanitize_archive_name("dir/My Mod [v1].ZIP", "zip"), "My Mod [v1].ZIP")
        self.assertEqual(cache.safe_archive_name("dir\\My:Mod?.7z", "7z"), "My_Mod_.7z")
        self.assertEqual(cache.safe_archive_name("CON.zip", "zip"), "_CON.zip")
        self.assertEqual(cache.safe_archive_name("com1.mod", cache.LOOSE), "_com1.mod")
        self.assertEqual(cache.safe_archive_name("script.nss", cache.LOOSE), "script.nss")
        self.assertIsNone(cache.safe_archive_name(123, "zip"))
        self.assertIsNone(cache.safe_archive_name("wrong.rar", "zip"))
        self.assertIsNone(cache.safe_archive_name("archive.zip", cache.LOOSE))
        self.assertIsNone(cache.safe_archive_name("noext", cache.LOOSE))
        self.assertIsNone(cache.safe_archive_name("...zip", "zip"))
        self.assertIsNone(cache.safe_archive_name("a" * 237 + ".zip", "zip"))


if __name__ == "__main__":
    unittest.main()
