"""Find the source files to read. Test code is outside the source boundary."""

from __future__ import annotations

import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree

from executables import cmake_commands
from ros_source import read_source, say


TEST_FOLDERS = {"test", "tests"}
CPP_SUFFIXES = {".cpp", ".cc", ".cxx", ".hpp", ".h"}
CPP_FRAMEWORK = re.compile(r'^[ \t]*#[ \t]*include\s*["<](?:gtest/gtest\.h|gmock/gmock\.h|catch2/|catch\.hpp|doctest)', re.MULTILINE)
CPP_TEST = re.compile(r"^[ \t]*(?:(?:TYPED_)?TEST(?:_[A-Z]+)?|MOCK_(?:CONST_)?METHOD\w*)\s*\(", re.MULTILINE)
PY_FRAMEWORK = re.compile(r"^[ \t]*(?:import|from)[ \t]+(?:[\w., \t]*,[ \t]*)?(?:pytest|unittest|launch_testing\w*|launch_pytest)\b",
                          re.MULTILINE)
PY_TEST = re.compile(r"^(?:async[ \t]+)?def[ \t]+test_", re.MULTILINE)
PY_PROGRAM = re.compile(r"^(?:def[ \t]+main\b|if[ \t]+__name__\b)", re.MULTILINE)
PY_LAUNCH_TEST = re.compile(r"^def[ \t]+generate_test_description\b", re.MULTILINE)
# These commands build nothing. Every other command can, also a macro of the project.
CMAKE_NEUTRAL = re.compile(r"cmake_\w+|project|find_package|set|list|option|include|message|string|file|endif|add_compile_options"
                           r"|add_definitions|include_directories|ament_(?:auto_find_build_dependencies|export_\w+|package)")


@lru_cache(maxsize=None)
def package_name(manifest: Path) -> str | None:
    try:
        # The parser cannot decode every encoding that a manifest can declare; it ignores the declaration of a string.
        text = read_source(manifest)
        return None if text is None else (ElementTree.fromstring(text).findtext("name") or "").strip() or None
    except ElementTree.ParseError as error:
        say(f"warning: cannot read {manifest}: {error}", file=sys.stderr)
        return None


def package_folder(path: Path, root: Path) -> tuple[str, Path]:
    for parent in path.parents:
        manifest = parent / "package.xml"
        if manifest.is_file() and (name := package_name(manifest)):
            return name, parent
        if parent == root:
            break
    return "(unpackaged)", root


def in_test_folder(path: Path, root: Path) -> bool:
    return any(part.lower() in TEST_FOLDERS for part in path.relative_to(root).parts)


def is_test_file(path: Path) -> bool:
    """Tell whether the content is a test. A name such as `test_bench_driver.cpp` alone is no evidence."""
    if path.suffix != ".py" and path.suffix not in CPP_SUFFIXES or not os.access(path, os.R_OK):
        return False
    words = re.split(r"[._]", path.stem.lower())
    named = bool({words[0], words[-1]} & TEST_FOLDERS)
    text = read_source(path) or ""
    if path.suffix == ".py":
        return path.name == "conftest.py" or bool(PY_LAUNCH_TEST.search(text) or named and (
            PY_FRAMEWORK.search(text) or PY_TEST.search(text) and not PY_PROGRAM.search(text)))
    # Two of three: a test name, a test framework, and a test or a mock.
    return named + bool(CPP_FRAMEWORK.search(text)) + bool(CPP_TEST.search(text)) >= 2


def builds_only_tests(cmake: Path) -> bool:
    """Tell whether everything that a package builds is inside `if(BUILD_TESTING)`."""
    branches: list[bool] = []
    found = False
    for name, arguments, _ in cmake_commands(read_source(cmake) or ""):
        if name == "if":
            branches.append("BUILD_TESTING" in arguments and not {"NOT", "OR"} & set(arguments))
        elif name in {"else", "elseif"} and branches:
            branches[-1] = False
        elif name == "endif" and branches:
            branches.pop()
        elif not CMAKE_NEUTRAL.fullmatch(name):
            if not any(branches):
                return False
            found = True
    return found


@lru_cache(maxsize=None)
def is_test_package(folder: Path) -> bool:
    """Tell whether a package is made for tests: its name says so, and it does not build anything else."""
    words = str(package_name(folder / "package.xml")).lower().split("_")
    if words[-1] == "tests":
        return True
    if not {*TEST_FOLDERS, "testing"} & set(words):
        return False
    if (folder / "CMakeLists.txt").is_file():
        return builds_only_tests(folder / "CMakeLists.txt")
    files = [path for path in sorted(folder.rglob("*.py")) if path.name not in {"setup.py", "__init__.py"}]
    return bool(files) and all(in_test_folder(path, folder) or is_test_file(path) for path in files)


def is_test_root(root: Path) -> bool:
    """Tell whether the user selected test code: a test directory, or a place inside of one or of a test package."""
    if root.name.lower() in TEST_FOLDERS:
        return True
    folder = next((path for path in [root, *root.parents] if (path / "package.xml").is_file()), None)
    return folder is not None and (in_test_folder(root, folder) or is_test_package(folder))


def source_files(root: Path, suffixes: set[str]) -> tuple[list[Path], list[Path]]:
    """Return the files to read and the test code, in a stable order. A full file name can stand for a suffix.

    Directory links are followed, and each directory is read once.
    """
    files, seen = [], set()
    for directory, children, names in os.walk(root, followlinks=True):
        real = os.path.realpath(directory)
        # colcon marks its build, install and log directories with COLCON_IGNORE.
        if real in seen or "COLCON_IGNORE" in names and Path(directory) != root:
            children.clear()
            continue
        seen.add(real)
        children.sort()
        files.extend(Path(directory, name) for name in names if name in suffixes or Path(name).suffix in suffixes)
    files = sorted((p for p in files if p.is_file()), key=lambda p: p.relative_to(root).as_posix())
    if is_test_root(root):
        return files, []
    read, tests = [], []
    for path in files:
        folder = package_folder(path, root)[1]
        is_test = in_test_folder(path, root) or (folder / "package.xml").is_file() and is_test_package(folder) or is_test_file(path)
        (tests if is_test else read).append(path)
    return read, tests
