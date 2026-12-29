"""Read QoS settings from C++ expressions, local variables, constants and helper parameters."""

from __future__ import annotations

import re
from dataclasses import replace

from cpp_source import CppFile, CppFunction, arguments, find_line
from qos import DURATIONS, PROFILES, SETTINGS, SYSTEM_DEFAULT, Setting, State, join, policy, profile, seconds, unknown
from ros_source import Expression


CLASSES = {"SensorDataQoS": "sensor_data", "ParametersQoS": "parameters", "ServicesQoS": "services_default",
           "ParameterEventsQoS": "parameter_events", "RosoutQoS": "rosout_default",
           "SystemDefaultsQoS": "system_default", "ClockQoS": "sensor_data"}
RMW_PROFILE = re.compile(r"(?:rmw|rcl|rcl_(?=action_qos_profile_status))_?(?:(action)_)?qos_profile_(\w+)")
FIXED = {"reliable": ("reliability", "reliable"), "best_effort": ("reliability", "best_effort"),
         "durability_volatile": ("durability", "volatile"), "transient_local": ("durability", "transient_local"),
         "keep_all": ("history", "keep_all")}
INTEGER = r"(?:unsigned|int|long|(?:std::)?size_t|(?:std::)?u?int\d+_t)"
UNITS = {"nanoseconds": 1e-9, "ns": 1e-9, "microseconds": 1e-6, "us": 1e-6, "milliseconds": 1e-3, "ms": 1e-3,
         "seconds": 1, "s": 1, "minutes": 60, "min": 60, "hours": 3600, "h": 3600}
# Calls that do not change an argument. Other calls count as a change unless the source shows the function.
READERS = re.compile(r"if|while|for|switch|return|create_\w+|advertise\w*|subscribe\w*|make_(?:shared|unique)|\w*QoS|QoSInitialization"
                     r"|from_rmw|KeepLast|Subscriber|SubscriberFilter|static_cast|move|min|max|to_string|sizeof|RCLCPP_\w+"
                     r"|declare_parameter|set_parameter|\w*Duration|(?:nano|micro|milli)?seconds|push_back|emplace_back|bind")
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
        self.known: dict[tuple, tuple[Expression, State | None]] = {}
        self.functions: dict[str, list[CppFunction]] = {}
        for file in files:
            for *_, function in file.functions:
                self.functions.setdefault(function.name, []).append(function)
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
            return self.defaults(file, line)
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
            known = match and "_".join(filter(None, match.groups()))
            if kind == "qos" and known in PROFILES:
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
        match = re.search(r"((?:::)?\w+(?:::\w+)*)\s*(?:const\s*)?&?\s*$", prefix)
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
        # The entry keeps the expression, because the key uses the identity of its bindings.
        key = (id(expression.file), expression.position, name, kind, id(expression.bindings))
        if key not in self.known:
            self.known[key] = expression, self.look_up(expression, name, kind, level)
        return self.known[key][1]

    def look_up(self, expression: Expression, name: str, kind: str, level: int) -> State | None:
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
        others = [] if file.unread else [visible[1:], [item for item in self.headers if item not in visible]]
        for files in ([file], *others):
            if values := self.constants(files, name, file.at(file.classes, position)):
                return self.read(values[0], kind, level + 1) if len({value.text for value in values}) == 1 else None
        return None

    def constants(self, files: list[CppFile], name: str, cls: str | None) -> list[Expression]:
        """Return the values of a constant that `cls` can use: its own, or one outside of all classes."""
        *scope, name = name.split("::")
        found = []
        for file in files:
            for match in re.finditer(rf"\b{re.escape(name)}\b", file.code):
                owner = file.scope(match.start())[1]
                prefix = re.split(r"[;{}]", file.code[max(0, match.start() - 300):match.start()])[-1]
                if file.at(file.functions, match.start()) or prefix.count("(") > prefix.count(")") \
                        or owner and owner != (scope[-1] if scope else cls):
                    continue
                if declared := self.declaration(file, match.start(), match.end()):
                    # A constructor can give a constant member another value.
                    fixed = declared[1] and (not owner or re.search(r"\b(?:static|constexpr)\b", prefix) or not any(
                        re.search(rf"[:,]\s*{re.escape(name)}\s*[({{]", item.code) for item in self.visible(file)))
                    found.append(Expression(declared[0] if fixed else f"{name}?", file, match.start()))
            for match in re.finditer(rf"#[ \t]*define[ \t]+{re.escape(name)}[ \t]+([^\n\\]+)", file.source):
                found.append(Expression(match.group(1).strip(), file, match.start(1)))
        return found

    def is_loop(self, code: str, brace: int) -> bool:
        """Tell whether the braces that open at `brace` are the body of a loop."""
        before = code[max(0, brace - 600):brace].rstrip()
        depth = 0
        for i in range(len(before) - 1, -1, -1):
            depth += (before[i] == ")") - (before[i] == "(")
            if not depth:
                return bool(re.search(r"\b(?:for|while)\s*$" if before[i] == "(" else r"\bdo$", before[:i] if before[i] == "(" else before))
        return False

    def other_branch(self, file: CppFile, start: int, end: int) -> bool:
        """Tell whether the preprocessor can keep code at `end` without the code at `start`."""
        depth = 0
        for match in re.finditer(r"^[ \t]*#[ \t]*(if|el|endif)", file.source[start:end], re.MULTILINE):
            depth += {"if": 1, "endif": -1}.get(match.group(1), 0)
            if depth < 0 or match.group(1) == "el" and not depth:
                return True
        return False

    def can_change(self, file: CppFile, start: int, end: int) -> bool:
        """Tell whether the use of a variable at code[start:end] lets other code change it."""
        before, after = file.code[max(0, start - 600):start].rstrip(), file.code[end:end + 200]
        if re.match(r"\s*(?:\+\+|--|[-+*/%|&^]=)", after) or re.search(r"(?:\+\+|--|>>|[(,=]\s*&)$", before) \
                or re.search(r"(?<!const )(?:auto|\b\w*QoS|\bint|\bsize_t)\s*&\s*\w+\s*[=({]$", before) and not re.search(
                    r"\bconst\s+[\w:]+\s*&\s*\w+\s*[=({]$", before):
            return True
        if not re.match(r"\s*[,)]", after):
            return False
        index = depth = 0
        for i in range(len(before) - 1, -1, -1):
            char = before[i]
            depth += (char in ")]}") - (char in "([{")
            index += char == "," and depth == 0
            if depth < 0 or char == ";":
                break
        called = re.search(r"(\w+)\s*(?:<[^<>;]*(?:<[^<>;]*>)?[^<>;]*>)?\s*$", before[:i]) if depth < 0 and before[i] == "(" else None
        if not called or READERS.fullmatch(called.group(1)):
            return False
        # A declaration such as `rclcpp::QoS copy(qos)` also has this form.
        if re.search(r"(?:QoS|auto|qos_profile_t|\bint|size_t)\s*$", before[:called.start()]):
            return False
        functions = [item for item in self.functions.get(called.group(1), []) if index < len(item.parameters)]
        return not functions or any(index in item.writable for item in functions)

    def local(self, expression: Expression, name: str, kind: str, start: int, level: int,
              state: State | None = None) -> State | None:
        """Follow a parameter or a local variable to the place where the expression uses it. None: not declared here."""
        file, position = expression.file, expression.position
        loops = [(begin + len(header), end) for header, begin, end, _ in file.blocks
                 if start <= begin and begin + len(header) < position < end and self.is_loop(file.code, begin + len(header))]
        declared_at = start
        for match in re.finditer(rf"(?<![\w.:])(?<!->){re.escape(name)}\b", file.code[start:max([position, *(end for _, end in loops)])]):
            at, end = start + match.start(), start + match.end()
            here = replace(expression, position=at)
            nothing = unknown(kind, name, file, find_line(file.source, at))
            prefix = re.split(r"[;{}]", file.code[start:at])[-1]
            body = file.scope(at)[0]
            if at >= position and not any(declared_at < begin and at < finish for begin, finish in loops):
                continue
            always = at < position and (not body or body[0] <= position < body[1]) \
                and not re.search(r"\b(?:if|else|for|while|do|case|default)\b|\?|&&|\|\|", prefix) \
                and prefix.count("(") >= prefix.count(")") \
                and not self.other_branch(file, at, position)
            if declared := self.declaration(file, at, end):
                if at < position and body and body[0] <= position < body[1]:
                    declared_at = at
                    new = self.read(replace(here, text=declared[0]), kind, level + 1)
                    state = new if always else join(state, new)
                continue
            # A lambda parameter, or the variable of a range loop, hides the outer variable.
            typed = re.search(r"([\w>])[\s&*]+$|\bauto\s*&*\s*\[[^\]]*$", prefix)
            word = re.search(r"(\w+)\s*$", prefix)
            if typed and not (word and word.group(1) in NOT_TYPES) and re.match(r"\s*(?:[,)\]]|:(?!:))", file.code[end:]):
                state = nothing
                continue
            if state is None:
                continue
            after = file.source[end:]
            if re.match(r"\s*=(?!=)", after):
                value = self.value(file, end + after.index("=") + 1)
                new = self.read(replace(here, text=value), kind, level + 1)
            elif kind == "qos" and re.match(r"\s*\.", after):
                changed = self.change(state, self.value(file, end), here, level)
                new = changed[0] if changed else nothing
            elif self.can_change(file, at, end):
                new = nothing
            else:
                continue
            state = new if always else join(state, new)
        return state
