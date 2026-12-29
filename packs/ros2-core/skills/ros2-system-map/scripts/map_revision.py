"""Record which source, target environment and time a map belongs to."""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path


def git(folder: Path, *arguments: str) -> str | None:
    """Return the output of a git command that only reads, or None when it fails."""
    # Variables such as GIT_DIR would select another repository, for example inside a git hook.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        # A repository can name a program for `core.fsmonitor`, and `status` would start it.
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(folder), *arguments], capture_output=True, text=True,
                              errors="surrogateescape", stdin=subprocess.DEVNULL,
                              env={**environment, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
    except OSError:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def repository_folders(root: Path) -> list[Path]:
    """Return the repositories in the source root, and the root itself when a repository around it holds its files."""
    found, seen = [], set()
    for directory, children, names in os.walk(root, followlinks=True):
        real = os.path.realpath(directory)
        if real in seen or "COLCON_IGNORE" in names and Path(directory) != root:
            children.clear()
            continue
        seen.add(real)
        # A submodule and a worktree have a file with this name.
        if ".git" in children or ".git" in names:
            found.append(Path(directory))
        children[:] = sorted(name for name in children if name != ".git")
    if root not in found:
        files = git(root, "ls-files", "--", ".")
        # Git also fails when the repository around the root belongs to another user; its commit is then unknown.
        if files or files is None and any((folder / ".git").exists() for folder in root.parents):
            found.insert(0, root)
    return found


def names_filter(folder: Path) -> bool:
    """Tell whether the configuration of the repository names a filter program, which `git status` would start."""
    return any(git(folder, "config", scope, "--includes", "--get-regexp", r"^filter\.") for scope in ("--local", "--worktree"))


def repository(folder: Path, root: Path) -> dict[str, object]:
    # The pages and JSON files of this command can be in the source tree, and the map does not read such files.
    changes = None if names_filter(folder) else git(
        folder, "status", "--porcelain", "--no-renames", "--untracked-files=all", "--ignore-submodules=dirty", "--", ".",
        ":(exclude)*.html", ":(exclude)*.json")
    return {"folder": folder.relative_to(root).as_posix(), "commit": git(folder, "rev-parse", "--verify", "--quiet", "HEAD"),
            "uncommitted": None if changes is None else bool(changes)}


def map_revision(root: Path, page_folder: Path, environment: str | None) -> dict[str, object]:
    """Describe this map. Raise ValueError when SOURCE_DATE_EPOCH is not a time."""
    fixed = os.environ.get("SOURCE_DATE_EPOCH")
    try:
        moment = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(fixed) if fixed else None))
    except (ValueError, OverflowError, OSError) as error:
        raise ValueError(f"SOURCE_DATE_EPOCH is not a number of seconds: {fixed}") from error
    sourced = os.environ.get("ROS_DISTRO")
    return {"repositories": [repository(folder, root) for folder in repository_folders(root)],
            "environment": {"name": environment or sourced or None,
                            "origin": "option" if environment else "sourced environment" if sourced else "unknown"},
            "time": moment, "time_origin": "SOURCE_DATE_EPOCH" if fixed else "clock",
            "root": Path(os.path.relpath(root, page_folder)).as_posix()}


def is_revision(item: object) -> bool:
    """Tell whether a part of an earlier page has the form that `map_revision` gives it."""
    def text(value: object) -> bool:
        return value is None or isinstance(value, str)

    return isinstance(item, dict) and all(isinstance(item.get(key), str) for key in ("time", "time_origin", "root")) \
        and re.fullmatch(r"[\dTZ:-]+", item["time"]) is not None \
        and isinstance(item.get("environment"), dict) and text(item["environment"].get("name")) \
        and isinstance(item.get("repositories"), list) and all(
            isinstance(entry, dict) and isinstance(entry.get("folder"), str) and text(entry.get("commit"))
            and entry.get("uncommitted") in (True, False, None) for entry in item["repositories"])
