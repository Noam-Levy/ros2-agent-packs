"""Texts that depend on launch arguments, kept as trees so that each launch view can work them out."""

from __future__ import annotations

import ast
import operator
import posixpath
import re
from typing import Callable, NamedTuple


# ("text", value), ("unknown", source text, file), ("argument", name tree, default tree or None), or (operation, *trees).
Tree = tuple
TRUTH = {"true": True, "1": True, "false": False, "0": False}
COMPARISONS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
               ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}


class Known(NamedTuple):
    """What is known about a text. `symbol` is equal for two texts only when their values are equal."""
    value: object
    symbol: str
    tail: str = ""  # when the value is not known: the known text at its end

    @property
    def shown(self) -> str:
        """Return the value, or the expression that the source has for it."""
        return re.sub("\0[^\0]*\0", "", self.symbol)

    @property
    def is_open(self) -> bool:
        """Tell whether not even the start of the text is known."""
        return self.value is None and self.symbol.startswith(("\0", "$("))


def literal(value: object) -> Tree:
    return "text", value


def unresolved_argument(name: str) -> Known:
    return Known(None, f"$(var {name})")


def hidden(mark: object) -> str:
    """Return a part of a symbol that is not shown. It keeps texts apart that look equal and can have different values."""
    return "\0" + str(mark).replace("\0", "\1") + "\0"


def joined(*parts: Known) -> Known:
    symbol = "".join(part.symbol for part in parts)
    tail = ""
    for part in parts:
        tail = tail + str(part.value) if part.value is not None else part.tail
    return Known(symbol if all(part.value is not None for part in parts) else None, symbol, tail)


def python_value(source: str) -> str | None:
    """Work out a Python expression of constants, as `PythonExpression` does; None when it holds anything else."""
    def work_out(item: ast.AST) -> object:
        if isinstance(item, ast.Constant):
            return item.value
        if isinstance(item, ast.BoolOp):
            value = None
            for part in item.values:
                value = work_out(part)
                if bool(value) is isinstance(item.op, ast.Or):
                    break
            return value
        if isinstance(item, ast.UnaryOp) and isinstance(item.op, ast.Not):
            return not work_out(item.operand)
        if isinstance(item, ast.IfExp):
            return work_out(item.body if work_out(item.test) else item.orelse)
        if isinstance(item, ast.Compare) and len(item.ops) == 1 and type(item.ops[0]) in COMPARISONS:
            return COMPARISONS[type(item.ops[0])](work_out(item.left), work_out(item.comparators[0]))
        if isinstance(item, (ast.List, ast.Tuple)):
            return [work_out(part) for part in item.elts]
        if isinstance(item, ast.BinOp) and isinstance(item.op, ast.Add):
            return work_out(item.left) + work_out(item.right)
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute) and item.func.attr in {"lower", "upper", "strip"} \
                and not item.args and isinstance(value := work_out(item.func.value), str):
            return getattr(value, item.func.attr)()
        raise ValueError
    try:
        return str(work_out(ast.parse(source.strip(), mode="eval").body))
    except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError):
        return None


def negated(value: str) -> str | None:
    found = TRUTH.get(value.strip().lower())
    return None if found is None else str(not found).lower()


OPERATIONS: dict[str, Callable[..., object]] = {
    "path": lambda *parts: posixpath.join(*parts),
    "share": lambda package: f"$(find-pkg-share {package})",
    "python": lambda *parts: python_value("".join(parts)),
    "not": negated,
    "equals": lambda first, second: str(first == second).lower(),
}


def evaluate(tree: Tree, look_up: Callable[[str, "Known | None"], Known]) -> Known:
    """Work out a tree. `look_up` gives the value of a launch argument, from its name and its own default."""
    kind = tree[0]
    if kind == "text":
        return Known(tree[1], str(tree[1]))
    if kind == "unknown":
        return Known(None, hidden(tree[2]) + tree[1])
    parts = [evaluate(part, look_up) for part in tree[1:] if part is not None]
    if kind == "argument":
        if not isinstance(parts[0].value, str):
            return unresolved_argument(parts[0].symbol)
        return look_up(parts[0].value, parts[1] if len(parts) > 1 else None)
    if kind == "join" and all(part.value is None or isinstance(part.value, str) for part in parts):
        return joined(*parts)
    value = OPERATIONS[kind](*(part.value for part in parts)) if parts and all(isinstance(part.value, str) for part in parts) else None
    if value is not None:
        return Known(value, str(value))
    symbols = [part.symbol for part in parts]
    if kind in {"join", "python", "path"}:
        return Known(None, hidden(kind) + ("/" if kind == "path" else "").join(symbols))
    return Known(None, f"not {symbols[0]}" if kind == "not" else f"$({kind} {' '.join(symbols)})")


def unescaped(part: Tree) -> Tree:
    return literal(re.sub(r"\\(.)", r"\1", part[1])) if part[0] == "text" else part


def markup_tree(source: str, file: str) -> Tree:
    """Read a text of an XML or YAML launch file, with its nested `$(...)` substitutions."""
    def read(position: int, inside: bool) -> tuple[list[Tree], int]:
        parts, start, quote = [], position, ""
        while position < len(source):
            if source.startswith("$(", position):
                parts.append(literal(source[start:position]))
                inner, end = read(position + 2, True)
                parts.append(substitution(inner, source[position:end]))
                start = position = end
            elif inside and not quote and source[position] == ")":
                return [*parts, literal(source[start:position])], position + 1
            elif source[position] == "\\":
                position += 2
            else:
                if inside and source[position] in (quote or "'\"") and (quote or source[position - 1] == " "):
                    quote = "" if quote else source[position]
                position += 1
        return [*parts, literal(source[start:])], position

    def substitution(parts: list[Tree], written: str) -> Tree:
        # The first part is always a text; it starts with the name of the substitution.
        name, _, first = parts[0][1].lstrip().partition(" ")
        given = [part for part in [literal(first), *parts[1:]] if part != literal("")]
        given = [literal(part[1].strip()) if len(given) == 1 and part[0] == "text" else part for part in given]
        if given and given[0][0] == given[-1][0] == "text" and re.match(r"""(['"]).*(?<!\\)\1$""", given[0][1][:1] + given[-1][1][-2:]):
            given[0] = literal(given[0][1][1:])
            given[-1] = literal(given[-1][1][:-1])
        given = [unescaped(part) for part in given]
        value = given[0] if len(given) == 1 else ("join", *given)
        if name == "var" and given:
            return "argument", value, None
        if name == "find-pkg-share" and given:
            return "share", value
        if name == "dirname":
            return literal("$(dirname)")
        if name == "eval" and given:
            return ("python", *given)
        return "unknown", written, file

    parts = [unescaped(part) for part in read(0, False)[0] if part != literal("")]
    return parts[0] if len(parts) == 1 else ("join", *parts) if parts else literal("")
