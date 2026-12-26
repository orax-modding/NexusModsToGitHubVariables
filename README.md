# NexusModsToGitHubVariables

Write a TOML file of GitHub Actions variables from the Nexus Mods mods of one user for one game,
then sync these variables to GitHub.

For each mod, the script reads the public Nexus Mods GraphQL API (no API key needed) and writes one
table per GitHub repository:

```toml
["orax-Valheim-mods/AFK"]
NEXUSMODS_FILE_ID = 8200398
NEXUSMODS_MOD_ID = 15749645078956
```

- `NEXUSMODS_FILE_ID` is the master file ID on Nexus Mods: the file group ID (`groupId`) of the
  primary file. When a mod has several file groups, the primary file group is used and a warning
  names the others.
- `NEXUSMODS_MOD_ID` is the unique mod ID (`uid`) of the mod.
- The table name is `<owner>/<repository>`. The repository is the Nexus Mods mod name in PascalCase
  without spaces: `Rested delay` becomes `RestedDelay`.

Tables are sorted by repository name. Mods without a file on Nexus Mods are skipped with a
warning.

## Requirements

- [uv](https://docs.astral.sh/uv/) (recommended), or Python 3.12+ with the `requests`, `tomli-w`
  and `PyGithub` packages.

`uv` reads `pyproject.toml`, installs the dependencies in `.venv` and uses the versions pinned in
`uv.lock`.

## Usage

```shell
uv run nexusmods_user_mods_to_toml.py \
    --user 0R4X --game valheim --owner orax-Valheim-mods \
    --output GitHubVariables.toml
```

From another directory, add `--directory`:

```shell
uv run --directory <path-to-this-repo> nexusmods_user_mods_to_toml.py \
    --user 0R4X --game valheim --owner orax-Valheim-mods \
    --output GitHubVariables.toml
```

| option     | role                                                     | example                |
| ---------- | -------------------------------------------------------- | ---------------------- |
| `--user`   | Nexus Mods username (profile name)                       | `0R4X`                 |
| `--game`   | Nexus Mods game domain, from `nexusmods.com/<game>/`     | `valheim`              |
| `--owner`  | GitHub owner prefixed to the repository names            | `orax-Valheim-mods`    |
| `--output` | TOML file to write                                       | `GitHubVariables.toml` |

Without `uv`, run the script with the project environment (`.venv\Scripts\python.exe
nexusmods_user_mods_to_toml.py ...` on Windows, `.venv/bin/python` elsewhere), or install the two
dependencies in your Python environment: `pip install requests tomli-w PyGithub`.

## Windows batch file

`Valheim\SCRIPTS\update_github_variables.bat` (outside this repository) runs the command for the
user `0R4X` on Valheim and writes `GitHubVariables_valheim.toml` next to the batch file. It finds
this project with `uv run --directory`. Double-click it, or start it from a terminal:

```bat
Valheim\SCRIPTS\update_github_variables.bat
```

## Synchronise GitHub variables

`sync_github_variables.py` reads a TOML file and creates or updates the GitHub Actions repository
variables of each listed repository. It uses `tomllib` to read the file and PyGithub to call the
GitHub REST API:

```shell
uv run sync_github_variables.py --file ../../Valheim/SCRIPTS/GitHubVariables_valheim.toml --dry-run
uv run sync_github_variables.py --file ../../Valheim/SCRIPTS/GitHubVariables_valheim.toml
```

`Valheim\SCRIPTS\sync_github_variables.bat` (outside this repository) runs the second command
for `GitHubVariables_valheim.toml` next to the batch file, like `update_github_variables.bat`.
Double-click it, or start it from a terminal.

- Each table key becomes a variable, in uppercase. Strings, numbers and booleans are accepted.
- A missing variable is created. A variable with another value is updated.
- A variable that already has the right value is not rewritten, unless `--force` is given.
- No variable is deleted: variables of the repository that are absent from the file stay in
  place. The script can run again safely.
- The token is read from `GITHUB_TOKEN` or `GH_TOKEN`. When neither is set, the script uses
  `gh auth token`, so a `gh` login is enough. A classic token needs the `repo` scope.

| option      | role                                                  | example                                      |
| ----------- | ----------------------------------------------------- | -------------------------------------------- |
| `--file`    | TOML file to read (default: `GitHubVariables.toml` next to the script) | `../../Valheim/SCRIPTS/GitHubVariables_valheim.toml` |
| `--repo`    | Only process this repository (repeatable)             | `orax-Valheim-mods/AFK`                      |
| `--dry-run` | Show the changes without sending them                 |                                              |
| `--force`   | Rewrite variables that already have the right value   |                                              |

The script exits with 0 when every repository succeeds, 1 when a repository or a variable
fails, and 2 for a configuration or file error.

The written file has the format read by `sync_github_variables.py` (one table per repository, one
key per GitHub Actions variable).
