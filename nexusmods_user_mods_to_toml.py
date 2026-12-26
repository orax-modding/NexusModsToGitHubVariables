#!/usr/bin/env python3
"""Write a GitHub Actions variables TOML file from a Nexus Mods user's mods.

The script lists every mod published by a Nexus Mods user for one game through the
public GraphQL API (no API key needed), reads the master file ID and the unique mod
ID of each mod, and writes one TOML table per mod:

    ["orax-Valheim-mods/AFK"]
    NEXUSMODS_FILE_ID = 8200398
    NEXUSMODS_MOD_ID = 15749645078956

NEXUSMODS_FILE_ID is the file group ID (groupId) shared by the mod files on Nexus Mods.
NEXUSMODS_MOD_ID is the unique mod ID (uid) of the mod.
Each repository name is the Nexus Mods mod name in PascalCase without spaces, so
"Rested delay" becomes "RestedDelay".

Usage:
    uv run nexusmods_user_mods_to_toml.py --user 0R4X --game valheim \
        --owner orax-Valheim-mods --output GitHubVariables.toml
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import tomli_w

GRAPHQL_URL = "https://api.nexusmods.com/v2/graphql"
PAGE_SIZE = 80  # The API caps the page size at 80 mods.
REQUEST_TIMEOUT = 30
USER_AGENT = "orax-modding-nexusmods-to-github-variables/0.1.0"

USER_QUERY = """
query ($name: String!) {
  userByName(name: $name) {
    memberId
    name
  }
}
"""

GAME_QUERY = """
query ($domainName: String!) {
  game(domainName: $domainName) {
    id
    name
  }
}
"""

MODS_QUERY = """
query ($gameId: String!, $uploaderId: String!, $offset: Int!, $count: Int!) {
  mods(
    filter: {
      gameId: { value: $gameId, op: EQUALS }
      uploaderId: { value: $uploaderId }
    }
    sort: { createdAt: { direction: ASC } }
    offset: $offset
    count: $count
  ) {
    totalCount
    nodes {
      modId
      uid
      name
    }
  }
}
"""

MOD_FILES_QUERY = """
query ($modId: ID!, $gameId: ID!) {
  modFiles(modId: $modId, gameId: $gameId) {
    groupId
    category
    primary
  }
}
"""


class NexusError(Exception):
    """Anything the operator needs to fix; reported as a single error line."""


@dataclass(frozen=True)
class User:
    member_id: str
    name: str


@dataclass(frozen=True)
class Game:
    id: str
    name: str


@dataclass(frozen=True)
class Mod:
    mod_id: int
    uid: int
    name: str


def configure_console() -> None:
    """Force UTF-8 so accents and non-ASCII mod names show on Windows terminals."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


class NexusClient:
    """Minimal client for the public Nexus Mods GraphQL API."""

    def __init__(self) -> None:
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": USER_AGENT})

    def execute(self, query: str, variables: dict[str, object]) -> dict[str, Any]:
        """Run one GraphQL query and return its data object."""
        try:
            response = self._session.post(
                GRAPHQL_URL,
                json={"query": query, "variables": variables},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
        except requests.RequestException as error:
            raise NexusError(f"Nexus Mods API request failed: {error}") from error

        try:
            payload = response.json()
        except ValueError as error:
            raise NexusError("Nexus Mods API returned invalid JSON.") from error

        errors = payload.get("errors")
        if errors:
            messages = "; ".join(str(item.get("message", item)) for item in errors)
            raise NexusError(f"Nexus Mods API error: {messages}")

        data = payload.get("data")
        if not isinstance(data, dict):
            raise NexusError("Nexus Mods API returned no data.")
        return data


def resolve_user(client: NexusClient, name: str) -> User:
    """Return the Nexus Mods user matching the profile name."""
    data = client.execute(USER_QUERY, {"name": name})
    user = data.get("userByName")
    if not isinstance(user, dict):
        raise NexusError(f"Nexus Mods user '{name}' not found.")
    return User(member_id=str(user["memberId"]), name=str(user["name"]))


def resolve_game(client: NexusClient, domain: str) -> Game:
    """Return the Nexus Mods game matching the URL domain (for example valheim)."""
    data = client.execute(GAME_QUERY, {"domainName": domain})
    game = data.get("game")
    if not isinstance(game, dict):
        raise NexusError(f"Nexus Mods game '{domain}' not found.")
    return Game(id=str(game["id"]), name=str(game["name"]))


def fetch_mods(client: NexusClient, game: Game, user: User) -> list[Mod]:
    """List all mods of the user for the game, page by page."""
    mods: list[Mod] = []
    offset = 0
    total = None
    while total is None or offset < total:
        data = client.execute(
            MODS_QUERY,
            {
                "gameId": game.id,
                "uploaderId": user.member_id,
                "offset": offset,
                "count": PAGE_SIZE,
            },
        )
        result = data.get("mods")
        if not isinstance(result, dict):
            raise NexusError("Nexus Mods API returned no mod list.")
        nodes = result.get("nodes") or []
        if not nodes:
            break
        for node in nodes:
            mods.append(
                Mod(
                    mod_id=int(node["modId"]),
                    uid=int(node["uid"]),
                    name=str(node["name"]),
                )
            )
        offset += len(nodes)
        total = int(result.get("totalCount") or 0)
    return mods


def repository_name(mod_name: str) -> str:
    """Turn a Nexus Mods mod name into a GitHub repository name.

    Words are split on characters that GitHub does not allow in a repository name
    and the first letter of each word is capitalized, so "Rested delay" becomes
    "RestedDelay" and existing capitals are preserved.
    """
    words = re.findall(r"[A-Za-z0-9]+", mod_name)
    return "".join(word[:1].upper() + word[1:] for word in words)


def master_file_id(client: NexusClient, game: Game, mod: Mod) -> int | None:
    """Return the file group ID (master file ID) of the mod, or None when it has no file."""
    data = client.execute(MOD_FILES_QUERY, {"modId": str(mod.mod_id), "gameId": game.id})
    files = [
        file for file in (data.get("modFiles") or []) if file.get("groupId") is not None
    ]
    if not files:
        return None

    # The primary file is the master file; fall back to the MAIN category, then the first file.
    main_file = next((file for file in files if file.get("primary") == 1), None)
    if main_file is None:
        main_file = next((file for file in files if file.get("category") == "MAIN"), files[0])
    group_ids = {int(file["groupId"]) for file in files}
    if len(group_ids) > 1:
        print(
            f"Warning: {mod.name} has several file group IDs {sorted(group_ids)}; "
            f"using {main_file['groupId']} from the primary file.",
            file=sys.stderr,
        )
    return int(main_file["groupId"])


def build_tables(
    client: NexusClient,
    game: Game,
    mods: list[Mod],
    owner: str,
) -> dict[str, dict[str, int]]:
    """Return the TOML document: one table per mod, sorted by repository name."""
    entries: list[tuple[str, Mod]] = []
    seen: dict[str, Mod] = {}
    for mod in mods:
        repository = repository_name(mod.name)
        if not repository:
            print(
                f"Warning: '{mod.name}' gives an empty repository name; skipped.",
                file=sys.stderr,
            )
            continue
        key = repository.lower()
        if key in seen:
            raise NexusError(
                f"Mods '{seen[key].name}' and '{mod.name}' both map to repository '{repository}'."
            )
        seen[key] = mod
        entries.append((repository, mod))
    entries.sort(key=lambda entry: entry[0].lower())

    tables: dict[str, dict[str, int]] = {}
    for repository, mod in entries:
        file_id = master_file_id(client, game, mod)
        if file_id is None:
            print(
                f"Warning: {mod.name} (mod {mod.mod_id}) has no file on Nexus Mods; skipped.",
                file=sys.stderr,
            )
            continue
        tables[f"{owner}/{repository}"] = {
            "NEXUSMODS_FILE_ID": file_id,
            "NEXUSMODS_MOD_ID": mod.uid,
        }
    return tables


def write_toml(path: Path, tables: dict[str, dict[str, int]]) -> None:
    """Serialize the tables with tomli-w and write the file with LF line endings."""
    text = tomli_w.dumps(tables)
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as error:
        raise NexusError(f"Cannot write '{path}': {error}") from error


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Write a GitHub Actions variables TOML file listing the Nexus Mods mods "
            "of one user for one game."
        )
    )
    parser.add_argument("--user", required=True, help="Nexus Mods username, e.g. 0R4X")
    parser.add_argument(
        "--game",
        required=True,
        help="Nexus Mods game domain, from nexusmods.com/<game>/, e.g. valheim",
    )
    parser.add_argument(
        "--owner",
        required=True,
        help="GitHub owner (user or organization) prefixed to the repository names",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="TOML file to write, e.g. GitHubVariables.toml",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = parse_args(argv)
    client = NexusClient()
    try:
        owner = args.owner.strip().strip("/")
        if not owner:
            raise NexusError("The GitHub owner must not be empty.")
        user = resolve_user(client, args.user.strip())
        game = resolve_game(client, args.game.strip().lower())
        mods = fetch_mods(client, game, user)
        print(f"{user.name}: {len(mods)} mod(s) for {game.name}.")
        if not mods:
            raise NexusError(f"No mods found for user '{user.name}' in game '{game.name}'.")
        tables = build_tables(client, game, mods, owner)
        if not tables:
            raise NexusError("No mod with a file on Nexus Mods; no TOML file written.")
        write_toml(args.output, tables)
    except NexusError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    print(f"Wrote {len(tables)} table(s) to {args.output.resolve()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
