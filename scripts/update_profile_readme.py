#!/usr/bin/env python3
"""Update marked dynamic sections of a GitHub profile README.

Input contract (JSON, schema_version 1), expected from Nagoya's repo/badge map:

    {
      "schema_version": 1,
      "repos": [
        {
          "name": "sistema-comunicacao-interna",
          "url": "https://github.com/rede-muse-lucinei/sistema-comunicacao-interna",
          "description": "Barramento de mensagens entre agentes",
          "language": "Python",
          "topics": ["multiagente", "python"],
          "badges": [
            {"label": "CI", "image_url": "https://img.shields.io/badge/CI-ok-green",
             "url": "https://github.com/.../actions"}
          ]
        }
      ],
      "badges": [
        {"label": "Python", "image_url": "https://img.shields.io/badge/Python-3.12-blue"}
      ]
    }

Rules:
- Only the interior of marked sections is rewritten; manual content outside
  the markers is preserved byte for byte (apart from newline style, which is
  detected and kept).
- Markers in the README:
      <!-- KODAMA:BEGIN repos --> ... <!-- KODAMA:END repos -->
      <!-- KODAMA:BEGIN badges --> ... <!-- KODAMA:END badges -->
  A section present in the data but missing/duplicated/unpaired in the README
  is an error and nothing is written. A section absent from the data is left
  untouched.
- Deterministic output (sorted items, no timestamps), so rerunning with the
  same input is idempotent.
- Fail-safe: missing/invalid input, unknown fields, non-HTTPS URLs or an
  explicitly empty section (without --allow-empty) exit non-zero and leave
  the README untouched. Writes are atomic (temp file + os.replace).
- --dry-run prints a unified diff and writes nothing. --check exits 1 when
  the README would change (for CI), 0 when already up to date.

Stdlib only, Python 3.11+.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCHEMA_VERSION = 1
SECTIONS = ("repos", "badges")


class InputError(ValueError):
    """Invalid input data or README markers; nothing must be written."""


@dataclass(frozen=True, slots=True)
class Badge:
    label: str
    image_url: str
    url: str | None = None


@dataclass(frozen=True, slots=True)
class Repo:
    name: str
    url: str
    description: str = ""
    language: str = ""
    topics: tuple[str, ...] = ()
    badges: tuple[Badge, ...] = ()


@dataclass(frozen=True, slots=True)
class ProfileData:
    repos: tuple[Repo, ...] | None = None
    badges: tuple[Badge, ...] | None = None


# ---------------------------------------------------------------- validation

def _require_str(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise InputError(f"{field}: expected a non-empty string")
    return value.strip()


def _require_https_url(value: Any, field: str) -> str:
    url = _require_str(value, field)
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc or any(c.isspace() for c in url):
        raise InputError(f"{field}: expected an https URL without spaces, got {url!r}")
    return url


def _reject_unknown(obj: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise InputError(f"{where}: unknown field(s): {', '.join(unknown)}")


def _parse_badge(raw: Any, where: str) -> Badge:
    if not isinstance(raw, dict):
        raise InputError(f"{where}: expected an object")
    _reject_unknown(raw, {"label", "image_url", "url"}, where)
    return Badge(
        label=_require_str(raw.get("label"), f"{where}.label"),
        image_url=_require_https_url(raw.get("image_url"), f"{where}.image_url"),
        url=_require_https_url(raw["url"], f"{where}.url") if "url" in raw else None,
    )


def _parse_repo(raw: Any, where: str) -> Repo:
    if not isinstance(raw, dict):
        raise InputError(f"{where}: expected an object")
    _reject_unknown(
        raw, {"name", "url", "description", "language", "topics", "badges"}, where
    )
    topics_raw = raw.get("topics", [])
    if not isinstance(topics_raw, list):
        raise InputError(f"{where}.topics: expected a list")
    badges_raw = raw.get("badges", [])
    if not isinstance(badges_raw, list):
        raise InputError(f"{where}.badges: expected a list")
    return Repo(
        name=_require_str(raw.get("name"), f"{where}.name"),
        url=_require_https_url(raw.get("url"), f"{where}.url"),
        description=_require_str(
            raw.get("description", ""), f"{where}.description", allow_empty=True
        ),
        language=_require_str(
            raw.get("language", ""), f"{where}.language", allow_empty=True
        ),
        topics=tuple(
            _require_str(t, f"{where}.topics[{i}]") for i, t in enumerate(topics_raw)
        ),
        badges=tuple(
            _parse_badge(b, f"{where}.badges[{i}]") for i, b in enumerate(badges_raw)
        ),
    )


def parse_data(raw: Any, *, allow_empty: bool = False) -> ProfileData:
    if not isinstance(raw, dict):
        raise InputError("data: expected a JSON object")
    _reject_unknown(raw, {"schema_version", *SECTIONS}, "data")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise InputError(f"data.schema_version: expected {SCHEMA_VERSION}")
    if not any(section in raw for section in SECTIONS):
        raise InputError("data: no section present; refusing to guess")

    parsed: dict[str, tuple[Any, ...] | None] = {}
    for section in SECTIONS:
        if section not in raw:
            parsed[section] = None
            continue
        items = raw[section]
        if not isinstance(items, list):
            raise InputError(f"data.{section}: expected a list")
        if not items and not allow_empty:
            raise InputError(
                f"data.{section}: empty list would wipe the section; "
                "pass --allow-empty if that is intentional"
            )
        parser = _parse_repo if section == "repos" else _parse_badge
        parsed[section] = tuple(parser(item, f"{section}[{i}]") for i, item in enumerate(items))

    repos = parsed["repos"]
    if repos:
        names = [r.name.casefold() for r in repos]
        if len(set(names)) != len(names):
            raise InputError("data.repos: duplicate repo name")
        urls = [r.url for r in repos]
        if len(set(urls)) != len(urls):
            raise InputError("data.repos: duplicate repo url")
    return ProfileData(repos=repos, badges=parsed["badges"])


def load_data(path: Path, *, allow_empty: bool = False) -> ProfileData:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"cannot read data file {path}: {exc.strerror or exc}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(f"data file {path} is not valid JSON: {exc}") from exc
    return parse_data(raw, allow_empty=allow_empty)


# ----------------------------------------------------------------- rendering

def _escape_text(text: str) -> str:
    collapsed = " ".join(text.split())
    return (
        collapsed.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _escape_url(url: str) -> str:
    return url.replace("(", "%28").replace(")", "%29")


def _render_badge(badge: Badge) -> str:
    image = f"![{_escape_text(badge.label)}]({_escape_url(badge.image_url)})"
    if badge.url:
        return f"[{image}]({_escape_url(badge.url)})"
    return image


def render_repos(repos: tuple[Repo, ...]) -> str:
    if not repos:
        return "_Nenhum repositório listado._"
    lines = ["| Repositório | Descrição | Linguagem | Tópicos |", "| --- | --- | --- | --- |"]
    for repo in sorted(repos, key=lambda r: r.name.casefold()):
        name = f"[{_escape_text(repo.name)}]({_escape_url(repo.url)})"
        if repo.badges:
            badges = " ".join(
                _render_badge(b) for b in sorted(repo.badges, key=lambda b: b.label.casefold())
            )
            name = f"{name}<br>{badges}"
        topics = ", ".join(_escape_text(t) for t in repo.topics)
        lines.append(
            f"| {name} | {_escape_text(repo.description)} | "
            f"{_escape_text(repo.language)} | {topics} |"
        )
    return "\n".join(lines)


def render_badges(badges: tuple[Badge, ...]) -> str:
    if not badges:
        return "_Nenhum badge listado._"
    return " ".join(
        _render_badge(b) for b in sorted(badges, key=lambda b: b.label.casefold())
    )


_RENDERERS = {"repos": render_repos, "badges": render_badges}


def _marker(section: str, kind: str) -> str:
    return f"<!-- KODAMA:{kind} {section} -->"


def update_readme_text(text: str, data: ProfileData) -> str:
    """Return README text with the data's sections regenerated.

    Raises InputError (writing nothing) on missing/duplicated/unpaired
    markers for any section present in the data.
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    normalized = text.replace("\r\n", "\n")

    for section in SECTIONS:
        items = getattr(data, section)
        if items is None:
            continue
        begin, end = _marker(section, "BEGIN"), _marker(section, "END")
        if normalized.count(begin) != 1 or normalized.count(end) != 1:
            raise InputError(
                f"README: expected exactly one {begin!r} and one {end!r}"
            )
        pattern = re.compile(
            re.escape(begin) + r".*?" + re.escape(end), flags=re.DOTALL
        )
        rendered = _RENDERERS[section](items)
        replacement = f"{begin}\n{rendered}\n{end}"
        normalized, count = pattern.subn(lambda _m: replacement, normalized, count=1)
        if count != 1:  # markers out of order (END before BEGIN)
            raise InputError(f"README: markers for section {section!r} are out of order")

    return normalized.replace("\n", newline)


# ----------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--readme", type=Path, required=True, help="path to README.md")
    parser.add_argument("--data", type=Path, required=True, help="path to JSON data file")
    parser.add_argument("--dry-run", action="store_true", help="print diff, write nothing")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if the README would change, write nothing",
    )
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="allow an explicitly empty section to clear its markers",
    )
    args = parser.parse_args(argv)

    try:
        data = load_data(args.data, allow_empty=args.allow_empty)
        try:
            original = args.readme.read_bytes().decode("utf-8")
        except OSError as exc:
            raise InputError(
                f"cannot read README {args.readme}: {exc.strerror or exc}"
            ) from exc
        except UnicodeDecodeError as exc:
            raise InputError(f"README {args.readme} is not valid UTF-8") from exc
        updated = update_readme_text(original, data)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if updated == original:
        print("README already up to date")
        return 0

    if args.dry_run or args.check:
        diff = difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=str(args.readme),
            tofile=f"{args.readme} (updated)",
        )
        sys.stdout.writelines(diff)
        return 1 if args.check else 0

    fd, tmp_name = tempfile.mkstemp(dir=args.readme.parent, prefix=".readme-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(updated.encode("utf-8"))
        os.replace(tmp_name, args.readme)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    print(f"updated {args.readme}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
