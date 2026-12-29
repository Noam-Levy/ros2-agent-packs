"""Read the parameters in a ROS 2 parameter file, in block style."""

from __future__ import annotations

import re
from typing import NamedTuple

from launch_markup import UnsupportedYaml, YAML_KEY, yaml_lines, yaml_scalar


# Plain scalars that YAML does not read as a text.
NOT_TEXT = re.compile(r"(?:true|false|yes|no|on|off|y|n|null|~)|[-+]?(?:\d[\d_]*\.?\d*|\.\d+)(?:e[-+]?\d+)?|[-+]?\.(?:inf|nan)|0x[0-9a-f]+", re.IGNORECASE)


class FileValue(NamedTuple):
    value: str | None  # None when it is not a text, or is not read
    written: str
    line: int


def full_key(keys: list[str]) -> str:
    return "/" + "/".join(key.strip("/") for key in keys if key.strip("/"))


def scalar(written: str) -> str | None:
    try:
        value = yaml_scalar(written)
    except UnsupportedYaml:
        return None
    return None if "$(" in value or value == written and NOT_TEXT.fullmatch(written) else value


def read_parameters(source: str) -> dict[str, dict[str, FileValue]]:
    """Return node key -> parameter -> value. Raise UnsupportedYaml when a part that is not read can hold other values."""
    found: dict[str, dict[str, FileValue]] = {}
    path: list[tuple[int, str]] = []
    skipped, brackets, last = None, 0, None
    for indent, text, number in yaml_lines(source):
        if brackets > 0:
            brackets += flow_depth(text or "")
            continue
        if skipped is not None and indent > skipped:
            continue
        skipped = None
        if text is None:
            raise UnsupportedYaml
        while path and path[-1][0] >= indent and not (text.startswith("-") and path[-1][0] == indent):
            path.pop()
        if re.match(r"-(\s|$)", text):
            keys = [name for _, name in path]
            if "ros__parameters" in keys[:-1]:
                start = keys.index("ros__parameters")
                found.setdefault(full_key(keys[:start]), {})[".".join(keys[start + 1:])] = FileValue(None, text, number)
            skipped, brackets = indent, flow_depth(text)
            continue
        match = YAML_KEY.match(text)
        if not match:
            # A plain text can go on in the next line.
            if last is None or indent <= last[0]:
                raise UnsupportedYaml
            last[1][last[2]] = last[1][last[2]]._replace(value=None)
            continue
        key, written = yaml_scalar(match.group(1)), match.group(2)
        keys = [name for _, name in path] + [key]
        if "ros__parameters" not in keys[:-1]:
            if written or key == "<<":
                raise UnsupportedYaml
            path.append((indent, key))
            continue
        if not written:
            path.append((indent, key))
            continue
        if key == "<<" or written.startswith("*") or re.match(r"\{\s*[^}\s]", written):
            raise UnsupportedYaml
        start = keys.index("ros__parameters")
        values = found.setdefault(full_key(keys[:start]), {})
        name = ".".join(keys[start + 1:])
        values[name] = FileValue(scalar(written), written, number)
        last = indent, values, name
        skipped, brackets = indent if written[0] in "|>" else None, flow_depth(written) if written[0] in "[{" else 0
    return found


def flow_depth(text: str) -> int:
    plain = re.sub(r"""'[^']*'|"[^"]*\"""", "", text)
    return sum(map(plain.count, "[{")) - sum(map(plain.count, "]}"))
