"""Read QoS settings from C++ expressions, local variables, constants and helper parameters."""

from __future__ import annotations

import re
from dataclasses import replace

from cpp_source import CppFile, arguments, find_line
from qos import DURATIONS, SETTINGS, SYSTEM_DEFAULT, Setting, State, join, policy, profile, seconds, unknown
from ros_source import Expression


CLASSES = {"SensorDataQoS": "sensor_data", "ParametersQoS": "parameters", "ServicesQoS": "services_default",
           "ParameterEventsQoS": "parameter_events", "RosoutQoS": "rosout_default",
           "SystemDefaultsQoS": "system_default", "ClockQoS": "sensor_data"}
RMW_PROFILE = re.compile(r"(?:rmw|rcl|rcl_action)_qos_profile_(\w+)|rcl_action_qos_profile_(status_default)")
FIXED = {"reliable": ("reliability", "reliable"), "best_effort": ("reliability", "best_effort"),
         "durability_volatile": ("durability", "volatile"), "transient_local": ("durability", "transient_local"),
         "keep_all": ("history", "keep_all")}
INTEGER = r"(?:unsigned|int|long|(?:std::)?size_t|(?:std::)?u?int\d+_t)"
UNITS = {"nanoseconds": 1e-9, "ns": 1e-9, "microseconds": 1e-6, "us": 1e-6, "milliseconds": 1e-3, "ms": 1e-3,
         "seconds": 1, "s": 1, "minutes": 60, "min": 60, "hours": 3600, "h": 3600}
NOT_TYPES = {"return", "else", "throw", "new", "delete", "case", "goto", "co_return", "co_yield", "co_await"}


def duration(text: str) -> object | None:
    number = r"(\d+(?:\.\d+)?)"
    if re.fullmatch(r"RMW_DURATION_(?:INFINITE|UNSPECIFIED)|RMW_QOS_\w+_DEFAULT", text):
        return "infinite"
    if match := re.fullmatch(rf"(?:std::)?chrono::(\w+)\s*[({{]\s*{number}\s*[)}}]|{number}(\w+)", text):
        unit, value = match.group(1) or match.group(4), match.group(2) or match.group(3)
        return seconds(float(value) * UNITS[unit]) if unit in UNITS else None
    if match := re.fullmatch(rf"(?:rclcpp::)?Duration\s*[({{]\s*{number}\s*,\s*{number}\s*[)}}]", text):
        return seconds(float(match.group(1)) + float(match.group(2)) * 1e-9)
    if match := re.fullmatch(rf"(?:rclcpp::)?Duration::from_(seconds|nanoseconds)\s*\(\s*{number}\s*\)", text):
        return seconds(float(match.group(2)) * UNITS[match.group(1)])
    if match := re.fullmatch(r"(?:rclcpp::)?Duration\s*[({]\s*(.+?)\s*[)}]", text):
        return duration(match.group(1))
    return None


def line_of(expression: Expression) -> int:
    """Return the line of the text, which starts at or after the position of the expression."""
    source, code, text = expression.file.source, expression.file.code, str(expression.text)
    start = source.find(text, expression.position)
    while start >= 0 and (source[start] != code[start] or source[start - 1:start].isalnum()):
        start = source.find(text, start + 1)
    return find_line(source, start if text and start >= 0 else expression.position)


class CppQos:
    def __init__(self, files: list[CppFile]) -> None:
        self.headers = [file for file in files if file.path.suffix in {".h", ".hpp"}]

    def visible(self, file: CppFile) -> list[CppFile]:
        return [file, *(item for item in self.headers if item.package == file.package and item is not file)]

    def read(self, expression: Expression, kind: str = "qos", level: int = 0) -> State:
        """Return the settings of an expression. `kind` is `qos`, or one setting that the expression gives."""
        text, file = re.sub(r"^this\s*->\s*", "", str(expression.text).strip()), expression.file
        line = line_of(expression)
        nothing = unknown(kind, text, file, line)
        if level > 12:
            return nothing
        if kind == "qos" and not text:
            return profile("default", "default", "rmw_qos_profile_default", file, line)
        if kind != "qos" and (value := self.literal(text, kind)) is not None:
            return {kind: Setting(value, "explicit", text, file, line)}
        if kind in {"qos", "depth"} and re.fullmatch(r"\d+[uUlLzZ]*", text):
            depth = {"depth": Setting(int(re.sub(r"\D", "", text)) or SYSTEM_DEFAULT, "explicit", text, file, line)}
            return depth if kind == "depth" else {**self.defaults(file, line), **depth}
        if kind == "qos" and re.search(rf"\.as_int\(\)$|^static_cast<\s*{INTEGER}\s*>", text):
            return {**self.defaults(file, line), **unknown("depth", text, file, line)}
        head = re.match(r"(?:::)?((?:\w+::)*\w+)\s*", text)
        if not head:
            return nothing
        name, end = head.group(1), head.end()
        if text[end:end + 1] in {"(", "{"}:
            parsed = arguments(text, text, end)
            state = parsed and kind == "qos" and self.construct(name, parsed[0], expression, level)
            if not state:
                return nothing
            end = parsed[1] + 1
        else:
            match = RMW_PROFILE.fullmatch(name)
            known = match and (match.group(1) or f"action_{match.group(2)}")
            if kind == "qos" and known in {"default", "sensor_data", "parameters", "services_default", "parameter_events",
                                           "system_default", "rosout_default", "action_status_default"}:
                state = profile(known, "profile", name, file, line)
            else:
                state = self.name(expression, name, kind, level) or nothing
                if kind == "qos" and all(item.value is None for item in state.values()) and self.is_number(file, name):
                    state = {**self.defaults(file, line), **unknown("depth", text, file, line)}
        rest = text[end:].strip()
        if not rest:
            return state
        changed = self.change(state, rest, expression, level) if kind == "qos" else None
        return changed[0] if changed and not changed[1] else nothing

    def is_number(self, file: CppFile, name: str) -> bool:
        """Tell whether every declaration of a name gives it an integer type, so that it can only be a depth."""
        types = {match.group(1) for item in self.visible(file)
                 for match in re.finditer(rf"([\w:]+)\s*&?\s+{re.escape(name)}\b", item.code)} - NOT_TYPES
        return bool(types) and all(re.fullmatch(INTEGER, item) for item in types)

    def defaults(self, file: CppFile, line: int) -> State:
        return profile("default", "default", "rmw_qos_profile_default", file, line)

    def literal(self, text: str, kind: str) -> object | None:
        if kind in DURATIONS:
            return duration(text)
        return None if kind == "depth" else policy(kind, text)

    def construct(self, name: str, args: list[str], expression: Expression, level: int) -> State | None:
        """Read a constructor of rclcpp::QoS or of a class derived from it."""
        file, line = expression.file, line_of(expression)
        short = name.removeprefix("rclcpp::")
        if short == name and not re.search(rf"\busing\s+(?:namespace\s+rclcpp|rclcpp::{name})\s*;", file.code):
            return None
        if short in CLASSES:
            state = profile(CLASSES[short], "profile", name, file, line)
            if short == "ClockQoS":
                state["depth"] = replace(state["depth"], value=1)
            # The constructor takes only keep-all or keep-last from the profile.
            if state["history"].value == SYSTEM_DEFAULT:
                state["history"] = replace(state["history"], value="keep_last")
        elif short == "QoS" and args:
            state = self.read(replace(expression, text=args[1]), level=level + 1) if len(args) > 1 else self.defaults(file, line)
        else:
            return None
        return {**state, **self.initialization(args[0], expression, level)} if args else state

    def initialization(self, text: str, expression: Expression, level: int) -> State:
        """Read the first constructor argument: a history, a depth, or another QoS object."""
        file, line = expression.file, line_of(expression)

        def part(value: str, kind: str) -> State:
            return self.read(replace(expression, text=value), kind, level + 1)

        match = re.match(r"(?:rclcpp::)?(KeepLast|KeepAll|QoSInitialization(?:::from_rmw)?)\s*(?=[({])", text)
        parsed = match and arguments(text, text, match.end())
        if not parsed:
            state = part(text, "qos")
            # A number sets only the depth and does not replace the profile of a derived class.
            depth_only = all(item.provenance == "default" for key, item in state.items() if key != "depth")
            return {key: state[key] for key in ("history", "depth")} if depth_only else state
        args = parsed[0]
        if match.group(1) == "KeepAll":
            return {"history": Setting("keep_all", "explicit", text, file, line)}
        if match.group(1) == "KeepLast" and args:
            return {"history": Setting("keep_last", "explicit", text, file, line), **part(args[0], "depth")}
        if match.group(1) == "QoSInitialization::from_rmw" and args:
            state = part(args[0], "qos")
            history = state["history"]
            return {"history": replace(history, value="keep_last") if history.value == SYSTEM_DEFAULT else history,
                    "depth": state["depth"]}
        if match.group(1) == "QoSInitialization" and len(args) == 2:
            return {**part(args[0], "history"), **part(args[1], "depth")}
        return {**unknown("history", text, file, line), **unknown("depth", text, file, line)}

    def change(self, state: State, chain: str, expression: Expression, level: int) -> tuple[State, str] | None:
        """Apply `.reliable().keep_last(1)` or `.depth = 1`; return the state and the text after the changes."""
        file, line = expression.file, line_of(expression)
        while match := re.match(r"\s*\.\s*(\w+)\s*(\(|=(?!=))", chain):
            name = match.group(1)
            if match.group(2) == "=":
                value = chain[match.end():].split(";")[0].strip()
                if name not in SETTINGS:
                    return unknown("qos", chain, file, line), ""
                return {**state, **self.read(replace(expression, text=value), name, level + 1)}, ""
            parsed = arguments(chain, chain, match.end() - 1)
            if not parsed:
                return None
            args = parsed[0]
            if name in FIXED and not args:
                key, value = FIXED[name]
                state = {**state, key: Setting(value, "explicit", f"{name}()", file, line)}
            elif name == "keep_last" and len(args) == 1:
                state = {**state, "history": Setting("keep_last", "explicit", f"{name}({args[0]})", file, line),
                         **self.read(replace(expression, text=args[0]), "depth", level + 1)}
            elif name in SETTINGS and name != "depth" and len(args) == 1:
                state = {**state, **self.read(replace(expression, text=args[0]), name, level + 1)}
            elif name in SETTINGS and not args:
                return state, chain
            elif name != "get_rmw_qos_profile":
                return unknown("qos", chain, file, line), ""
            chain = chain[parsed[1] + 1:]
        return state, chain.strip()

    def declaration(self, file: CppFile, start: int, end: int) -> tuple[str, bool] | None:
        """Return (initial value, is const) when the name at code[start:end] is declared there."""
        prefix = re.split(r"[;{}]", file.code[max(0, start - 300):start])[-1]
        match = re.search(r"((?:::)?[\w:]+)\s*(?:const\s*)?&?\s*$", prefix)
        after = re.compile(r"\s*(=(?!=)|[({;])").match(file.code, end)
        if not match or not after or match.group(1) in NOT_TYPES or match.group(1).isdigit():
            return None
        constant, kind = bool(re.search(r"\bconst(?:expr)?\b", prefix)), match.group(1)
        if after.group(1) == "=":
            return self.value(file, after.end()), constant
        if after.group(1) == ";":
            return f"{kind}()", constant
        parsed = arguments(file.code, file.source, after.end() - 1)
        if not parsed:
            return None
        values = ", ".join(parsed[0])
        return (values if re.fullmatch(INTEGER, kind) else f"{kind}({values})"), constant

    def value(self, file: CppFile, start: int) -> str:
        """Return the source text from `start` to the end of its statement."""
        depth = 0
        for i in range(start, len(file.code)):
            char = file.code[i]
            depth += (char in "([{") - (char in ")]}")
            if depth < 0 or char == ";" and not depth:
                return file.source[start:i].strip()
        return ""

    def name(self, expression: Expression, name: str, kind: str, level: int) -> State | None:
        file, position = expression.file, expression.position
        function = min((item for item in file.functions if item[1] <= position < item[2]), default=None, key=lambda i: i[0])
        if function and name in function[3].parameters:
            value = (expression.bindings or {}).get(name)
            given = self.read(value, kind, level + 1) if value else unknown(kind, name, file, line_of(expression))
            body = next(start + len(header) for header, start, end, _ in file.blocks if (start, end) == function[1:3])
            return self.local(expression, name, kind, body, level, given)
        if function and (state := self.local(expression, name, kind, function[1], level)):
            return state
        visible = self.visible(file)
        for files in ([file], visible[1:], [item for item in self.headers if item not in visible]):
            if values := self.constants(files, name.split("::")[-1]):
                return self.read(values[0], kind, level + 1) if len({value.text for value in values}) == 1 else None
        return None

    def constants(self, files: list[CppFile], name: str) -> list[Expression]:
        found = []
        for file in files:
            for match in re.finditer(rf"\b{re.escape(name)}\b", file.code):
                if not file.at(file.functions, match.start()):
                    declared = self.declaration(file, match.start(), match.end())
                    if declared and declared[1]:
                        found.append(Expression(declared[0], file, match.start()))
            for match in re.finditer(rf"#[ \t]*define[ \t]+{re.escape(name)}[ \t]+([^\n\\]+)", file.source):
                found.append(Expression(match.group(1).strip(), file, match.start(1)))
        return found

    def local(self, expression: Expression, name: str, kind: str, start: int, level: int,
              state: State | None = None) -> State | None:
        """Follow a parameter or a local variable to the place where the expression uses it. None: not declared here."""
        file, position = expression.file, expression.position
        for match in re.finditer(rf"(?<![\w.:])(?<!->){re.escape(name)}\b", file.code[start:position]):
            at, end = start + match.start(), start + match.end()
            here = replace(expression, position=at)
            nothing = unknown(kind, name, file, find_line(file.source, at))
            prefix = re.split(r"[;{}]", file.code[start:at])[-1]
            body = file.scope(at)[0]
            always = (not body or body[0] <= position < body[1]) \
                and not re.search(r"\b(?:if|else|for|while|do|case|default)\b", prefix)
            if declared := self.declaration(file, at, end):
                if body and body[0] <= position < body[1]:
                    state = self.read(replace(here, text=declared[0]), kind, level + 1) if always else nothing
                continue
            if state is None:
                continue
            after = file.source[end:]
            called = re.search(r"(\w+)\s*(?:<[^<>]*>)?\s*\([^()]*$", prefix)
            if re.match(r"\s*=(?!=)", after):
                value = self.value(file, end + after.index("=") + 1)
                new = self.read(replace(here, text=value), kind, level + 1)
            elif kind == "qos" and re.match(r"\s*\.", after):
                changed = self.change(state, self.value(file, end), here, level)
                new = changed[0] if changed else nothing
            # ROS parameter functions write their result to an argument; `&name` lets a call do the same.
            elif re.match(r"\s*(?:\+\+|--|[-+*/%|&^]=)", after) or re.search(r"[(,]\s*&\s*$|(?:\+\+|--)\s*$", prefix) \
                    or called and "param" in called.group(1).lower():
                new = nothing
            else:
                continue
            state = new if always else join(state, new)
        return state
