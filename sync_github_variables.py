#!/usr/bin/env python3
"""Create or update GitHub Actions repository variables from a TOML file.

The script reads the TOML file written by nexusmods_user_mods_to_toml.py (one table per
repository, one key per variable):

    ["orax-Valheim-mods/AFK"]
    NEXUSMODS_FILE_ID = 8200398
    NEXUSMODS_MOD_ID = 15749645078956

For each repository, every key becomes a GitHub Actions repository variable. The TOML
file is read with tomllib and the GitHub API is called through PyGithub. A variable that
does not exist is created, a variable with another value is updated, and a variable that
already has the right value is not rewritten unless --force is given. No variable is
deleted, so the script can run again safely.

The GitHub token is read from GITHUB_TOKEN or GH_TOKEN, or from `gh auth token` when the
GitHub CLI is logged in.

Usage:
    uv run sync_github_variables.py --file GitHubVariables.toml --dry-run
    uv run sync_github_variables.py --file GitHubVariables.toml
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import requests
from github import Auth, Github, GithubException

NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RESERVED_PREFIX = "GITHUB_"


class SyncError(Exception):
    """Anything the operator needs to fix; reported as a single error line."""


def configure_console() -> None:
    """Force UTF-8 so accents and non-ASCII values show on Windows terminals."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def check_repository(value: object) -> str:
    """Return the repository name in OWNER/REPO form."""
    name = str(value)
    parts = name.split("/")
    if len(parts) != 2 or any(not part or any(char.isspace() for char in part) for part in parts):
        raise SyncError(f"Invalid repository name '{name}'; expected OWNER/REPO.")
    return name


def check_variable_name(key: object, repository: str) -> str:
    """Return the GitHub variable name: the TOML key in uppercase."""
    name = str(key).upper()
    if not NAME_PATTERN.match(name):
        raise SyncError(
            f"Invalid variable name '{key}' for '{repository}': use letters, digits and _, "
            "and do not start with a digit."
        )
    if name.startswith(RESERVED_PREFIX):
        raise SyncError(
            f"Invalid variable name '{name}' for '{repository}': the GITHUB_ prefix is "
            "reserved by GitHub."
        )
    return name


def check_variable_value(value: object, name: str, repository: str) -> str:
    """Return the variable value as the string expected by the GitHub API."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    raise SyncError(
        f"Unsupported value for '{name}' in '{repository}' ({type(value).__name__}); "
        "use a string, a number or a boolean."
    )


def load_variables(path: Path) -> dict[str, dict[str, str]]:
    """Read the TOML file and return the variables of each repository."""
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError as error:
        raise SyncError(f"TOML file not found: {path}") from error
    except OSError as error:
        raise SyncError(f"Cannot read '{path}': {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise SyncError(f"Invalid TOML in '{path}': {error}") from error

    if not isinstance(data, dict) or not data:
        raise SyncError(f"No repository found in '{path}'.")

    repositories: dict[str, dict[str, str]] = {}
    seen: dict[str, str] = {}
    for key, value in data.items():
        repository = check_repository(key)
        if repository.lower() in seen:
            raise SyncError(
                f"Repositories '{seen[repository.lower()]}' and '{repository}' differ only by case."
            )
        seen[repository.lower()] = repository
        if not isinstance(value, dict):
            raise SyncError(
                f'["{repository}"] must be a table of variables, for example NEXUSMODS_MOD_ID = 1.'
            )
        variables: dict[str, str] = {}
        for raw_name, raw_value in value.items():
            name = check_variable_name(raw_name, repository)
            if name in variables:
                raise SyncError(f"Variable '{name}' is defined twice for '{repository}'.")
            variables[name] = check_variable_value(raw_value, name, repository)
        repositories[repository] = variables
    return repositories


def resolve_token() -> str:
    """Return a GitHub token from the environment or from the GitHub CLI login."""
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        token = os.environ.get(name, "").strip()
        if token:
            return token

    gh = shutil.which("gh")
    if gh:
        try:
            result = subprocess.run(
                [gh, "auth", "token"],
                capture_output=True,
                check=False,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            result = None
        if result is not None and result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()

    raise SyncError(
        "No GitHub token found: set GITHUB_TOKEN or GH_TOKEN, or log in with 'gh auth login'."
    )


def describe_error(error: Exception) -> str:
    """Return a short one-line description of a GitHub or network error."""
    if isinstance(error, GithubException):
        message = ""
        if isinstance(error.data, dict):
            message = str(error.data.get("message") or "").strip()
        return f"HTTP {error.status}: {message}" if message else f"HTTP {error.status}"
    return str(error)


def preview(value: str, limit: int = 60) -> str:
    """Return the value on one line, cut to limit characters."""
    flat = value.replace("\r", "\\r").replace("\n", "\\n")
    if len(flat) > limit:
        return flat[: limit - 3] + "..."
    return flat


def sync_variables(
    github: Github,
    repositories: dict[str, dict[str, str]],
    force: bool,
    dry_run: bool,
) -> int:
    """Create or update the variables on GitHub and return the exit code."""
    created = updated = unchanged = failed = 0

    for repository_name, variables in repositories.items():
        print(f"== {repository_name} ({len(variables)} variable(s))")
        if not variables:
            print("   empty table, nothing to do")
            continue

        try:
            repository = github.get_repo(repository_name)
            existing = {
                variable.name.upper(): variable for variable in repository.get_variables()
            }
        except (GithubException, requests.RequestException) as error:
            print(f"   x cannot read the repository variables: {describe_error(error)}")
            failed += 1
            continue

        for name, value in variables.items():
            current = existing.get(name)
            if current is not None and not force and current.value == value:
                print(f"   = {name} (unchanged)")
                unchanged += 1
                continue

            action = "update" if current is not None else "create"
            if dry_run:
                print(f"   ~ {name} [{action}] = {preview(value)}")
            else:
                try:
                    if current is not None:
                        current.edit(value)
                    else:
                        repository.create_variable(name, value)
                except (GithubException, requests.RequestException) as error:
                    print(f"   x {name}: failed ({describe_error(error)})")
                    failed += 1
                    continue
                print(f"   + {name} ({action})")

            if current is not None:
                updated += 1
            else:
                created += 1

        print()

    if dry_run:
        print("Dry run: no change sent to GitHub.")
    print(
        f"Summary: {len(repositories)} repository(ies), {created} created, {updated} updated, "
        f"{unchanged} unchanged, {failed} failed."
    )
    return 1 if failed else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Create or update the GitHub Actions repository variables described in a TOML "
            "file."
        )
    )
    parser.add_argument(
        "-f",
        "--file",
        type=Path,
        default=Path(__file__).with_name("GitHubVariables.toml"),
        help="TOML file to read (default: GitHubVariables.toml next to this script)",
    )
    parser.add_argument(
        "-r",
        "--repo",
        action="append",
        default=[],
        metavar="OWNER/REPO",
        help="only process this repository (repeatable)",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="show the changes without sending them to GitHub",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="rewrite variables that already have the right value",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = parse_args(argv)
    try:
        repositories = load_variables(args.file)
        wanted = [item.strip() for item in args.repo if item.strip()]
        selected = {
            name: variables
            for name, variables in repositories.items()
            if not wanted or any(name.lower() == item.lower() for item in wanted)
        }
        if not selected:
            raise SyncError(
                f"No repository in '{args.file}' matches --repo ({', '.join(wanted)})."
            )

        token = resolve_token()
        print(f"File: {args.file.resolve()}")
        print(f"Repositories: {', '.join(selected)}")
        if wanted:
            print(f"Filter: {', '.join(wanted)}")
        print()

        github = Github(auth=Auth.Token(token))
        try:
            return sync_variables(github, selected, force=args.force, dry_run=args.dry_run)
        finally:
            github.close()
    except SyncError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
