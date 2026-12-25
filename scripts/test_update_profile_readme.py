"""Tests for update_profile_readme. Stdlib unittest; also runs under pytest."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from update_profile_readme import InputError, parse_data, update_readme_text

SCRIPT = Path(__file__).parent / "update_profile_readme.py"

README = """# Perfil

Texto manual antes.

<!-- KODAMA:BEGIN badges -->
conteudo velho
<!-- KODAMA:END badges -->

## Repositorios

<!-- KODAMA:BEGIN repos -->
conteudo velho
<!-- KODAMA:END repos -->

Texto manual depois, nao tocar.
"""

DATA = {
    "schema_version": 1,
    "repos": [
        {
            "name": "sistema-comunicacao-interna",
            "url": "https://github.com/rede-muse-lucinei/sistema-comunicacao-interna",
            "description": "Barramento | protocolo",
            "language": "Python",
            "topics": ["multiagente"],
            "badges": [
                {
                    "label": "CI",
                    "image_url": "https://img.shields.io/badge/CI-ok-green",
                    "url": "https://github.com/rede-muse-lucinei/sistema-comunicacao-interna/actions",
                }
            ],
        },
        {
            "name": "Central",
            "url": "https://github.com/rede-muse-lucinei/Central",
        },
    ],
    "badges": [
        {"label": "Python", "image_url": "https://img.shields.io/badge/Python-3.12-blue"}
    ],
}


class UpdateReadmeTextTests(unittest.TestCase):
    def test_generates_sections_and_preserves_manual_content(self) -> None:
        out = update_readme_text(README, parse_data(DATA))
        self.assertIn("Texto manual antes.", out)
        self.assertIn("Texto manual depois, nao tocar.", out)
        self.assertNotIn("conteudo velho", out)
        self.assertIn("[sistema-comunicacao-interna]", out)
        self.assertIn("Barramento \\| protocolo", out)  # pipe escaped in table
        self.assertIn("![Python](https://img.shields.io/badge/Python-3.12-blue)", out)
        # sorted by name, case-insensitive: Central before sistema-...
        self.assertLess(out.index("[Central]"), out.index("[sistema-comunicacao-interna]"))

    def test_idempotent(self) -> None:
        once = update_readme_text(README, parse_data(DATA))
        twice = update_readme_text(once, parse_data(DATA))
        self.assertEqual(once, twice)

    def test_absent_section_is_left_untouched(self) -> None:
        data = parse_data({"schema_version": 1, "badges": DATA["badges"]})
        out = update_readme_text(README, data)
        self.assertIn("conteudo velho", out)  # repos section untouched

    def test_missing_markers_fail(self) -> None:
        with self.assertRaises(InputError):
            update_readme_text("# sem marcadores\n", parse_data(DATA))

    def test_duplicated_markers_fail(self) -> None:
        broken = README + "\n<!-- KODAMA:BEGIN repos -->\n<!-- KODAMA:END repos -->\n"
        with self.assertRaises(InputError):
            update_readme_text(broken, parse_data(DATA))

    def test_crlf_is_preserved(self) -> None:
        out = update_readme_text(README.replace("\n", "\r\n"), parse_data(DATA))
        self.assertIn("\r\n", out)
        self.assertNotIn("\n", out.replace("\r\n", ""))


class ParseDataTests(unittest.TestCase):
    def test_missing_schema_version_fails(self) -> None:
        with self.assertRaises(InputError):
            parse_data({"repos": DATA["repos"]})

    def test_unknown_field_fails(self) -> None:
        with self.assertRaises(InputError):
            parse_data({"schema_version": 1, "repos": [{"name": "x", "url": "https://a.b/c", "stars": 3}]})

    def test_non_https_url_fails(self) -> None:
        with self.assertRaises(InputError):
            parse_data({"schema_version": 1, "repos": [{"name": "x", "url": "http://a.b/c"}]})

    def test_empty_section_fails_without_flag(self) -> None:
        with self.assertRaises(InputError):
            parse_data({"schema_version": 1, "repos": []})
        ok = parse_data({"schema_version": 1, "repos": []}, allow_empty=True)
        self.assertEqual(ok.repos, ())

    def test_no_section_fails(self) -> None:
        with self.assertRaises(InputError):
            parse_data({"schema_version": 1})

    def test_duplicate_repo_fails(self) -> None:
        repo = DATA["repos"][0]
        with self.assertRaises(InputError):
            parse_data({"schema_version": 1, "repos": [repo, repo]})


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.readme = self.dir / "README.md"
        self.data = self.dir / "data.json"
        self.readme.write_text(README, encoding="utf-8")
        self.data.write_text(json.dumps(DATA), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--readme", str(self.readme),
             "--data", str(self.data), *extra],
            capture_output=True, text=True, check=False,
        )

    def test_dry_run_shows_diff_and_writes_nothing(self) -> None:
        result = self.run_cli("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("+| [Central]", result.stdout)
        self.assertEqual(self.readme.read_text(encoding="utf-8"), README)

    def test_write_then_check_is_clean_and_idempotent(self) -> None:
        self.assertEqual(self.run_cli().returncode, 0)
        after_first = self.readme.read_text(encoding="utf-8")
        self.assertNotEqual(after_first, README)
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertEqual(self.readme.read_text(encoding="utf-8"), after_first)
        check = self.run_cli("--check")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_check_reports_pending_change(self) -> None:
        result = self.run_cli("--check")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.readme.read_text(encoding="utf-8"), README)

    def test_missing_data_file_fails_safely(self) -> None:
        self.data.unlink()
        result = self.run_cli()
        self.assertEqual(result.returncode, 2)
        self.assertIn("error:", result.stderr)
        self.assertEqual(self.readme.read_text(encoding="utf-8"), README)

    def test_invalid_json_fails_safely(self) -> None:
        self.data.write_text("{nao e json", encoding="utf-8")
        result = self.run_cli()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.readme.read_text(encoding="utf-8"), README)


if __name__ == "__main__":
    unittest.main()
