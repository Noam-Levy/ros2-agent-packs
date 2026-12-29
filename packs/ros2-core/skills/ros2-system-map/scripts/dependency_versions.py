"""Version candidates for external packages, from manifests and dependency files."""

from __future__ import annotations

import re
import sys
from itertools import combinations
from pathlib import Path

from cpp_source import blank, find_line
from executables import cmake_commands
from launch_markup import UnsupportedYaml, yaml_element, yaml_lines
from ros_source import evidence, read_source, say
from source_boundary import source_files


DEPENDENCY_FILES = {".repos", ".gitmodules", "CMakeLists.txt", "package.xml"}
DEPEND = re.compile(r"<(\w*depend)\b([^>]*)>\s*([\w.-]+)\s*</\1\s*>")
LIMIT = re.compile(r"""\bversion_(eq|lte|lt|gte|gt)\s*=\s*["']\s*([^"']*?)\s*["']""")
SIGNS = {"eq": "=", "lte": "<=", "lt": "<", "gte": ">=", "gt": ">"}
SUBMODULE = re.compile(r"""^[ \t]*\[submodule[ \t]+"([^"]*)"\](.*?)(?=^[ \t]*\[|\Z)""", re.MULTILINE | re.DOTALL)


def without_credentials(text: str) -> str:
    return re.sub(r"(\w://)[^/\s\"']*@", r"\1", text)


def repository(url: object) -> str:
    """Return host and path, which are the same for the https and the ssh address of a repository."""
    text = re.sub(r"^\w+://(?:[^/]*@)?|^[^/@:]+@", "", str(url)).rstrip("/").removesuffix(".git")
    host, _, path = text.partition("/") if "://" in str(url) else text.partition(":")
    return f"{host.lower()}/{path}"


class Candidates:
    """The declarations of one source tree: limits for packages, and revisions of repositories."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.limits: list[dict[str, object]] = []
        self.repositories: list[dict[str, object]] = []
        for path in source_files(root, DEPENDENCY_FILES)[0]:
            if (text := read_source(path)) is not None:
                read = {".repos": self.read_repos, ".gitmodules": self.read_submodules,
                        "CMakeLists.txt": self.read_cmake, "package.xml": self.read_manifest}
                read[path.name if path.name in read else path.suffix](path, text)

    def add(self, found: list, kind: str, path: Path, line: int, name: str | None, version: str | None,
            expression: str, url: str | None = None) -> None:
        found.append({"kind": kind, "name": name, "url": url and without_credentials(url), "version": version,
                      "expression": without_credentials(expression), "evidence": evidence(path, self.root, line)})

    def read_manifest(self, path: Path, text: str) -> None:
        text = re.sub(r"<!--.*?-->", lambda m: blank(m.group()), text, flags=re.DOTALL)
        for match in DEPEND.finditer(text):
            if limits := LIMIT.findall(match.group(2)):
                self.add(self.limits, "package.xml", path, find_line(text, match.start()), match.group(3),
                         ", ".join(f"{SIGNS[sign]} {version}" for sign, version in limits), " ".join(match.group().split()))
                condition = re.search(r"""\bcondition\s*=\s*("[^"]*"|'[^']*')""", match.group(2))
                self.limits[-1]["condition"] = condition and condition.group(1)[1:-1]

    def read_cmake(self, path: Path, text: str) -> None:
        for name, arguments, line in cmake_commands(text):
            values = [item.strip('"') for item in arguments]
            expression = f"{name}({' '.join(arguments)})"
            if name == "find_package" and len(values) > 1 and re.match(r"\d|\$", values[1]):
                known = re.fullmatch(r"\d+(\.\d+)*", values[1])
                sign = "=" if "EXACT" in values else ">="
                self.add(self.limits, name, path, line, values[0], f"{sign} {values[1]}" if known else None, expression)
            elif name in {"fetchcontent_declare", "externalproject_add"} and "GIT_REPOSITORY" in values[:-1]:
                url = values[values.index("GIT_REPOSITORY") + 1]
                tag = values[values.index("GIT_TAG") + 1] if "GIT_TAG" in values[:-1] else None
                self.add(self.repositories, name, path, line, values[0], tag if tag and "$" not in tag else None, expression, url)

    def read_submodules(self, path: Path, text: str) -> None:
        for match in SUBMODULE.finditer(text):
            values = dict(re.findall(r"^[ \t]*(\w+)[ \t]*=[ \t]*(.*?)[ \t]*$", match.group(2), re.MULTILINE))
            branch = values.get("branch")
            self.add(self.repositories, "submodule", path, find_line(text, match.start()), match.group(1), branch,
                     f"branch = {branch}" if branch else f"path = {values.get('path')}, no branch written", values.get("url"))

    def read_repos(self, path: Path, text: str) -> None:
        try:
            entries = yaml_element("", 1, yaml_lines(text), lambda _: None).children if yaml_lines(text) else []
        except UnsupportedYaml:
            say(f"warning: the YAML syntax of {path} is not supported; read its repositories by hand", file=sys.stderr)
            self.add(self.repositories, "repos", path, 1, None, None, "this YAML syntax is not supported")
            return
        for entry in (entry for item in entries if item.tag == "repositories" for entry in item.children):
            version = entry.attributes.get("version")
            self.add(self.repositories, "repos", path, entry.line, entry.tag, version,
                     f"version: {version}" if version else "no version written", entry.attributes.get("url"))

    def of(self, package: str) -> list[dict[str, object]]:
        """Return what can apply to a package. A repository applies when it has the name of the package."""
        def last(text: object) -> str:
            return re.split(r"[/:]", str(text).rstrip("/"))[-1].removesuffix(".git")

        return [item for item in self.repositories if package in {last(item["name"]), last(item["url"])}] \
            + [item for item in self.limits if item["name"] == package]


def number(text: str) -> tuple[int, ...] | None:
    if not re.fullmatch(r"v?\d+(\.\d+)*", text):
        return None
    parts = [int(part) for part in text.lstrip("v").split(".")]
    while parts and not parts[-1]:
        parts.pop()
    return tuple(parts)


def bounds(version: str) -> list[tuple[str, tuple[int, ...]]]:
    """Return (sign, number) for each limit in `>= 1.2, < 2`. A tag such as `v1.2.0` is one exact version."""
    found = []
    for part in version.split(", "):
        sign, _, text = part.rpartition(" ")
        if (value := number(text)) is not None:
            found.append((sign or "=", value))
    return found


def excluded(limits: list[tuple[str, tuple[int, ...]]]) -> bool:
    """Tell whether no version meets all limits."""
    lows = [(value, sign == ">") for sign, value in limits if sign in {">", ">=", "="}]
    highs = [(value, sign == "<") for sign, value in limits if sign in {"<", "<=", "="}]
    return any(low > high or low == high and (above or below) for low, above in lows for high, below in highs)


def is_conflict(candidates: list[dict[str, object]]) -> bool:
    """Tell whether two declarations cannot hold together. A branch and a version limit cannot be compared."""
    for one, other in combinations(candidates, 2):
        conditions = {item.get("condition") for item in (one, other)}
        if len(conditions) > 1 and None not in conditions:
            continue  # They can apply to different ROS distributions.
        if one["url"] and other["url"]:
            if repository(one["url"]) != repository(other["url"]):
                return True
            if one["version"] and other["version"] and one["version"] != other["version"]:
                return True
        elif excluded([limit for item in (one, other) for limit in bounds(str(item["version"] or ""))]):
            return True
    return False
