import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import steam_game


class SteamGameTest(unittest.TestCase):
    def test_app_id_for_supported_and_invalid_games(self):
        self.assertEqual(steam_game.app_id_for("k1"), "32370")
        self.assertEqual(steam_game.app_id_for("K2"), "208580")
        with self.assertRaises(ValueError):
            steam_game.app_id_for("k3")

    def test_acquire_requires_credentials(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                steam_game.acquire("k1", Path(td), {})

    def test_acquire_succeeds_with_password_login(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir = Path(td) / "game"

            captured_script = []

            def fake_run(cmd, log_path, stdin_text=None):
                self.assertEqual(cmd[1], "+runscript")
                captured_script.append(Path(cmd[2]).read_text(encoding="utf-8"))
                game_dir.mkdir(parents=True, exist_ok=True)
                (game_dir / "chitin.key").write_bytes(b"KEY ")
                (game_dir / "steamapps").mkdir(exist_ok=True)
                (game_dir / "intro.bik").write_bytes(b"BIK")
                out = "Success! App '32370' fully installed.\n"
                log_path.write_text(out, encoding="utf-8")
                return 0, out

            with mock.patch.object(steam_game, "_bootstrap_steamcmd", return_value=Path("/fake/steamcmd.sh")), \
                    mock.patch.object(steam_game, "_run_attempt", side_effect=fake_run) as run_mock:
                steam_game.acquire("k1", game_dir, {"STEAM_USERNAME": "u", "STEAM_PASSWORD": "p"})
                self.assertEqual(run_mock.call_count, 1)
                self.assertIn("app_update 32370 validate", captured_script[0])
                self.assertIn('login "u" "p"', captured_script[0])
                self.assertFalse((game_dir / "steamapps").exists())
                self.assertFalse((game_dir / "intro.bik").exists())

    def test_acquire_stops_on_rate_limit(self):
        with tempfile.TemporaryDirectory() as td:
            game_dir = Path(td) / "game"

            def fake_run(cmd, log_path, stdin_text=None):
                out = "FAILED (Rate Limit Exceeded)\n"
                log_path.write_text(out, encoding="utf-8")
                return 5, out

            with mock.patch.object(steam_game, "_bootstrap_steamcmd", return_value=Path("/fake/steamcmd.sh")), \
                    mock.patch.object(steam_game, "_run_attempt", side_effect=fake_run) as run_mock:
                with self.assertRaisesRegex(RuntimeError, "rate limit"):
                    steam_game.acquire("k2", game_dir, {
                        "STEAM_USERNAME": "u",
                        "STEAM_PASSWORD": "p",
                        "STEAM_GUARD_CODES": "CODE1 CODE2",
                    })
                self.assertEqual(run_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
