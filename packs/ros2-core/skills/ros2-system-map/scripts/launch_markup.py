"""Read XML launch files, and the simple block style of YAML launch files."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from xml.parsers import expat

from launch_source import LaunchFile, Scoped, setting


# Launch elements that configure no node, so that the map can leave them out.
IGNORED = {"let", "set_env", "unset_env", "append_env", "reset", "log", "log_info", "shutdown", "env"}
SEQUENCE_OF_ACTIONS = {"launch", "group"}
YAML_KEY = re.compile(r"""("[^"]*"|'[^']*'|[^\s"'#\[\]{}&*!|>%@`,?:-][^\s"'#:]*)\s*:(?:\s+(.*))?$""")


@dataclass
class Element:
    tag: str
    line: int
    attributes: dict[str, str] = field(default_factory=dict)
    children: list[Element] = field(default_factory=list)

    def setting(self, name: str, defaults: dict[str, str | None]) -> dict[str, object] | None:
        text = self.attributes.get(name)
        return None if text is None else markup_setting(text, defaults)


def markup_setting(text: str, defaults: dict[str, str | None]) -> dict[str, object]:
    def literal(item: str) -> str | None:
        return None if re.search(r"\$\((?!find-pkg-share [^()$]+\)|dirname\))", item) else item

    def default(match: re.Match) -> str:
        found = defaults.get(match.group(1).strip())
        return match.group() if found is None else found

    return setting(literal(text), literal(re.sub(r"\$\(var ([^()$]+)\)", default, text)), text)


def parse_xml(source: str) -> Element:
    root = Element("", 0)
    stack = [root]
    parser = expat.ParserCreate()

    def start(tag: str, attributes: dict[str, str]) -> None:
        element = Element(tag, parser.CurrentLineNumber, attributes)
        stack[-1].children.append(element)
        stack.append(element)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _: stack.pop()
    parser.Parse(source, True)
    return root.children[0]


class UnsupportedYaml(Exception):
    pass


def yaml_lines(source: str) -> list[tuple[int, str | None, int]]:
    """Return the lines that hold data. The text is None when a comment cannot be told from a string."""
    lines = []
    for number, raw in enumerate(source.splitlines(), 1):
        text = re.match(r"""(?:"[^"]*"|'[^']*'|(?<!\s)#|[^"'#])*""", raw.rstrip())
        rest = raw.rstrip()[text.end():]
        content = text.group().rstrip()
        if raw.lstrip().startswith("#") or not raw.strip() or raw.rstrip() == "---" or raw.startswith("%"):
            continue
        known = (not rest or rest.startswith("#")) and "\t" not in raw
        lines.append((len(raw) - len(raw.lstrip()), content.lstrip() if known else None, number))
    return lines


def yaml_items(lines: list) -> list[list]:
    """Split a block sequence into the lines of each item. The dash becomes part of the indent."""
    items: list[list] = []
    for indent, text, number in lines:
        if indent == lines[0][0] and (text is None or re.match(r"-(\s|$)", text)):
            rest = None if text is None else text[1:].lstrip()
            items.append([(indent + len(text or "") - len(rest or ""), rest, number)] if rest != "" else [])
        elif not items:
            raise UnsupportedYaml
        else:
            items[-1].append((indent, text, number))
    return items


def yaml_scalar(text: str) -> str:
    if quoted := re.fullmatch(r"""'([^']*)'|"([^"\\]*)\"""", text):
        return quoted.group(1) if quoted.group(1) is not None else quoted.group(2)
    if re.match(r"[\[\]{}&*!|>%@`\"',?]|-\s", text) or re.search(r":(\s|$)", text):
        raise UnsupportedYaml
    return text


def yaml_element(tag: str, line: int, lines: list, skip) -> Element:
    """Read a block mapping as an element: scalars become attributes, nested blocks become children."""
    element = Element(tag, line)
    i = 0
    while i < len(lines):
        indent, text, number = lines[i]
        match = YAML_KEY.match(text) if text is not None and indent == lines[0][0] else None
        if not match:
            raise UnsupportedYaml
        key, value = yaml_scalar(match.group(1)), match.group(2)
        end = i + 1
        while end < len(lines) and (lines[end][0] > indent or lines[end][0] == indent and lines[end][1]
                                    and re.match(r"-(\s|$)", lines[end][1])):
            end += 1
        block = lines[i + 1:end]
        if value is not None:
            if block or key in element.attributes:
                raise UnsupportedYaml
            # The value of a parameter can be a list; its text is shown as it is.
            simple = key == "value" and re.fullmatch(r"\[[^\[\]{}&*]*\]", value)
            element.attributes[key] = value if simple else yaml_scalar(value)
        elif not block:
            element.attributes[key] = ""
        elif block[0][1] is not None and block[0][1].startswith("-"):
            element.children.extend(yaml_sequence(key, number, block, skip))
        else:
            element.children.append(yaml_element(key, number, block, skip))
        i = end
    return element


def yaml_sequence(tag: str, line: int, block: list, skip) -> list[Element]:
    if tag not in SEQUENCE_OF_ACTIONS:
        return [yaml_element(tag, item[0][2], item, skip) for item in yaml_items(block) if item]
    group = Element(tag, line)
    for item in filter(None, yaml_items(block)):
        try:
            group.children.extend(yaml_actions(item, skip))
        except UnsupportedYaml:
            skip(item[0][2])
    return [group]


def yaml_actions(item: list, skip) -> list[Element]:
    """Read one `- action:` entry, which can hold a mapping or, for a group, a sequence."""
    holder = yaml_element("", item[0][2], item, skip)
    actions = [Element(key, item[0][2], {"value": value} if value else {}) for key, value in holder.attributes.items()]
    return [*holder.children, *actions]


def parse_yaml(source: str, file: LaunchFile) -> Element | None:
    """Return the launch element, or None if the file is not a launch file."""
    lines = yaml_lines(source)
    first = re.match(r"""(['"]?)launch\1\s*:(.*)""", lines[0][1] or "") if lines and lines[0][0] == 0 else None
    if not first:
        return None
    raw = source.splitlines()

    def skip(number: int) -> None:
        file.unresolved("this YAML syntax is not supported", raw[number - 1].strip(), number)

    try:
        if first.group(2):
            raise UnsupportedYaml
        return yaml_sequence("launch", lines[0][2], lines[1:], skip)[0]
    except UnsupportedYaml:
        skip(lines[0][2])
        return Element("launch", lines[0][2])


def read_markup(file: LaunchFile, root: Element) -> None:
    defaults: dict[str, str | None] = {}

    def declare(element: Element) -> None:
        for child in element.children:
            tag = child.tag.replace("-", "_")
            if tag == "arg" and element.tag != "include":
                name, default = child.attributes.get("name"), child.setting("default", defaults)
                known = default and (default["value"] if default["value"] is not None else default["default"])
                if name:
                    # A name that is set twice has no single default.
                    defaults[name] = None if name in defaults else known
                file.argument(setting(name, None, name or "?"), default, child.line)
            elif tag == "let" and element.tag != "include" and child.attributes.get("name"):
                defaults[child.attributes["name"]] = None
            else:
                declare(child)

    def parameter(child: Element, prefix: str, conditions=()) -> dict[str, object]:
        name = child.setting("name", defaults) or setting(None, None, "?")
        value = child.setting("value", defaults)
        if isinstance(name["value"], str) and value:
            return file.parameter(prefix + name["value"], value, str(value["expression"]), child.line, conditions)
        text = f"{prefix}{name['expression']} = {value['expression'] if value else '?'}"
        return file.parameter(None, None, text, child.line, conditions)

    def parameters(element: Element, prefix="") -> list[dict[str, object]]:
        found = []
        for child in element.children:
            if child.tag != "param":
                continue
            if path := child.setting("from", defaults):
                found.append(file.parameter_file(path, False, child.line))
            elif nested := parameters(child, f"{prefix}{child.attributes.get('name', '?')}."):
                found.extend(nested)
            else:
                found.append(parameter(child, prefix))
        return found

    def remapping(child: Element, conditions=()) -> dict[str, object]:
        source, target = child.setting("from", defaults), child.setting("to", defaults)
        text = " -> ".join(str(item["expression"]) if item else "?" for item in (source, target))
        return file.remapping(source, target, text, child.line, conditions)

    def own(element: Element) -> list[str]:
        return [f"{key} {element.attributes[key]}" for key in ("if", "unless") if key in element.attributes]

    def configured(kind: str, element: Element, scoped: Scoped, conditions: list[str], container=None) -> None:
        file.instance(kind, element.line, scoped, package=element.setting("pkg", defaults),
                      executable=element.setting("exec", defaults), plugin=element.setting("plugin", defaults),
                      name=element.setting("name", defaults), namespace=element.setting("namespace", defaults),
                      remappings=[remapping(c) for c in element.children if c.tag == "remap"],
                      parameters=parameters(element), conditions=conditions, container=container,
                      arguments=element.attributes.get("args"), ros_arguments=element.attributes.get("ros_args"))

    def walk(element: Element, scoped: Scoped, conditions: list[str]) -> None:
        for child in element.children:
            tag, inner = child.tag.replace("-", "_"), conditions + own(child)
            if tag in {"node", "lifecycle_node"}:
                configured("node", child, scoped, inner)
            elif tag in {"node_container", "load_composable_node"}:
                container = child.setting("target", defaults)
                if tag == "node_container":
                    configured("container", child, scoped, inner)
                    container = child.setting("name", defaults)
                for component in child.children:
                    if component.tag.replace("-", "_") == "composable_node":
                        configured("component", component, scoped, inner + own(component), container)
            elif tag == "group":
                if child.attributes.get("scoped", "true").lower() not in {"true", "1"}:
                    file.unresolved("this group also changes later actions, which the map does not follow",
                                    f"group scoped={child.attributes['scoped']}", child.line)
                walk(child, scoped, inner)
            elif tag == "include":
                path = child.setting("file", defaults)
                arguments = [{"name": c.attributes.get("name"), "value": c.setting("value", defaults),
                              "evidence": file.at(c.line)} for c in child.children if c.tag in {"arg", "let"}]
                if path:
                    file.include(path, arguments, inner, [], scoped, child.line)
                else:
                    file.unresolved("the include names no file", "include", child.line)
            elif tag in {"push_ros_namespace", "push_namespace"}:
                name = child.setting("namespace", defaults) or child.setting("value", defaults) or setting(None, None, "?")
                scoped += Scoped(namespaces=[{**name, "conditions": inner, "evidence": file.at(child.line)}])
            elif tag == "set_remap":
                scoped += Scoped(remappings=[remapping(child, inner)])
            elif tag in {"set_parameter", "set_parameters_from_file"}:
                path = child.setting("filename", defaults)
                scoped += Scoped(parameters=[
                    file.parameter_file(path, False, child.line, inner) if path else
                    parameter(child, "", inner)])
            elif tag != "arg" and tag not in IGNORED:
                text = " ".join([child.tag, *(f'{key}="{value}"' for key, value in child.attributes.items())])
                reason = "the map cannot tell if this process is a node" if tag == "executable" \
                    else "the map does not interpret this element"
                file.unresolved(reason, text, child.line)
                walk(child, scoped, inner)

    declare(root)
    walk(root, Scoped(), [])
