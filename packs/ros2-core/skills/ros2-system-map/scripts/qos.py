"""QoS settings with their provenance, and the DDS rules that compare two endpoints."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cpp_source import CppFile
    from python_source import PyFile


SETTINGS = ("history", "depth", "reliability", "durability", "deadline", "lifespan", "liveliness",
            "liveliness_lease_duration")
DURATIONS = {"deadline", "lifespan", "liveliness_lease_duration"}
# Weakest first. A publisher must offer at least what the subscriber requests.
POLICIES = {"reliability": ["best_effort", "reliable"], "durability": ["volatile", "transient_local"],
            "liveliness": ["automatic", "manual_by_topic"]}
UNDECIDED = {None, "system_default", "best_available"}
SYSTEM_DEFAULT = "system_default"
# (history, depth, reliability, durability, lifespan) from rmw/qos_profiles.h, rcl/logging_rosout.h and
# rcl_action/default_qos.h in Humble. No profile sets another liveliness or deadline.
PROFILES = {
    "default": ("keep_last", 10, "reliable", "volatile", "infinite"),
    "sensor_data": ("keep_last", 5, "best_effort", "volatile", "infinite"),
    "parameters": ("keep_last", 1000, "reliable", "volatile", "infinite"),
    "services_default": ("keep_last", 10, "reliable", "volatile", "infinite"),
    "parameter_events": ("keep_last", 1000, "reliable", "volatile", "infinite"),
    "system_default": (SYSTEM_DEFAULT, SYSTEM_DEFAULT, SYSTEM_DEFAULT, SYSTEM_DEFAULT, "infinite"),
    "rosout_default": ("keep_last", 1000, "reliable", "transient_local", 10.0),
    "action_status_default": ("keep_last", 1, "reliable", "transient_local", "infinite"),
}


@dataclass(frozen=True)
class Setting:
    value: object
    provenance: str  # explicit, profile, default or unknown
    source: str
    file: CppFile | PyFile
    line: int


State = dict  # setting name -> Setting


def profile(name: str, provenance: str, source: str, file: CppFile | PyFile, line: int) -> State:
    history, depth, reliability, durability, lifespan = PROFILES[name]
    values = {"history": history, "depth": depth, "reliability": reliability, "durability": durability,
              "deadline": "infinite", "lifespan": lifespan, "liveliness": SYSTEM_DEFAULT,
              "liveliness_lease_duration": "infinite"}
    return {key: Setting(value, provenance, source, file, line) for key, value in values.items()}


def unknown(kind: str, source: str, file: CppFile | PyFile, line: int) -> State:
    """Return unknown settings: all of them for the kind `qos`, or the one setting that `kind` names."""
    return {key: Setting(None, "unknown", source, file, line) for key in (SETTINGS if kind == "qos" else (kind,))}


def join(first: State | None, second: State | None) -> State | None:
    """Combine two possible states. A setting stays known when both give it the same value."""
    if first is None or second is None:
        return second if first is None else first
    return {key: item if item.value == second[key].value else
            replace(item, value=None, provenance="unknown", source=f"{item.source} or {second[key].source}")
            for key, item in first.items()}


def policy(kind: str, name: str) -> str | None:
    """Read `ReliabilityPolicy::BestEffort`, `ReliabilityPolicy.BEST_EFFORT` or the rmw constant."""
    match = re.search(rf"\b(?:QoS)?{kind}Policy(?:::|\.)(?:RMW_QOS_POLICY_{kind}_)?(\w+)$|\bRMW_QOS_POLICY_{kind}_(\w+)$", name,
                      re.IGNORECASE)
    if not match:
        return None
    value = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", match.group(1) or match.group(2)).lower()
    known = ["keep_last", "keep_all"] if kind == "history" else POLICIES[kind]
    return value if value in {*known, "system_default", "best_available"} else None


def seconds(value: float) -> object:
    # rmw reads a zero duration as "not specified", which DDS treats as infinite.
    return round(value, 9) or "infinite"


def compatible(setting: str, offered: object, requested: object) -> bool | None:
    """Apply the DDS request/offered rule for one setting; None when the values do not decide it."""
    if setting in POLICIES:
        ranks = POLICIES[setting]
        # Every middleware reads its own liveliness default the same way on both sides.
        if offered == ranks[-1] or requested == ranks[0] or setting == "liveliness" and offered == requested == SYSTEM_DEFAULT:
            return True
        if offered in UNDECIDED or requested in UNDECIDED:
            return None
        return ranks.index(offered) >= ranks.index(requested)
    if requested == "infinite":
        return True
    if offered is None or requested is None:
        return None
    return offered != "infinite" and offered <= requested


def compare(offered: dict, requested: dict) -> dict[str, object] | None:
    """Return the finding for a publisher and a subscriber, or None when all settings are known and equal."""
    pairs = {key: (offered[key]["value"], requested[key]["value"]) for key in SETTINGS}
    if "keep_all" in pairs["history"]:
        del pairs["depth"]
    rules = {key: compatible(key, *pairs[key]) for key in [*POLICIES, "deadline", "liveliness_lease_duration"]}
    failed = [key for key in pairs if rules.get(key) is False]
    open_rules = [key for key in pairs if key in rules and rules[key] is None]
    different = [key for key, (a, b) in pairs.items() if a != b and not UNDECIDED & {a, b}]
    unclear = [key for key, (a, b) in pairs.items() if None in (a, b) or a != b and UNDECIDED & {a, b}]

    def describe(keys: list[str]) -> str:
        return "; ".join(f"{key}: offered {text(pairs[key][0])}, requested {text(pairs[key][1])}" for key in keys)

    def text(value: object) -> str:
        return "unknown" if value is None else f"{value:g} s" if isinstance(value, float) else str(value)

    if failed:
        level, result, keys, message = "error", False, failed, f"Incompatible QoS. {describe(failed)}"
    elif open_rules:
        level, result, keys = "incomplete", None, open_rules
        message = f"Compatibility is not established. {describe(open_rules)}"
    elif different:
        level, result, keys, message = "warning", True, different, f"Compatible, but not equal. {describe(different)}"
    elif unclear:
        level, result, keys = "incomplete", True, unclear
        message = f"Compatible, but equality is not established. {describe(unclear)}"
    else:
        return None
    return {"type": "qos", "level": level, "compatible": result, "settings": keys, "message": message}
