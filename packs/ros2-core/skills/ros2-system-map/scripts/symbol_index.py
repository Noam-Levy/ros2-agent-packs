"""Index the functions and classes of a workspace, with the relationships that source proves."""

from __future__ import annotations

import ast
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from cpp_source import CPP_COMMENT_OR_LITERAL, CppFile, blank, closing, cpp_bases, find_line
from python_source import PyFile, dotted
from ros_source import evidence


CPP_CLASS = re.compile(r"\b(?<!enum )(?:class|struct|union)\s+(?:\w+\s+)*?((?:\w+\s*::\s*)*)(\w+)(?:\s+final)?\s*(?::(?!:)(.*))?$", re.DOTALL)
CPP_OPERATOR = re.compile(r"\boperator\s*(?:\(\s*\)|\[\s*\]|\"\"\s*\w+|[^\s\w(]+|[\w:<>&*\s]+?)(?=\s*\()")
CPP_SCOPE = r"((?:\w+\s*(?:<[^<>]*>)?\s*::\s*)*)"
CPP_CALL = re.compile(r"(?:(\w+(?:::\w+)*)\s*(\.|->|::)\s*)?(?<![\w~])(\w+)\s*(?:<[\w:\s,*&]*>)?\s*(?=\()")
CPP_CREATED = re.compile(r"\bmake_(?:shared|unique)\s*<\s*([\w:]+)|\bnew\s+([\w:]+)")
CPP_LITERAL_OR_SPACE = re.compile(CPP_COMMENT_OR_LITERAL.pattern + r"|(?P<directive>#(?:[^\n]*\\\n)*[^\n]*)"
                                  r"|(?P<nothing>(?<=[;,(){}\[\]=])\s+|\s+(?=[;,(){}\[\]=]))|(?P<space>\s+)", re.DOTALL)
CPP_CONDITIONAL = re.compile(r"^[ \t]*#[ \t]*(if|ifdef|ifndef|elif|elifdef|elifndef|else|endif)\b([^\n]*)", re.MULTILINE)
CPP_CATCH = re.compile(r"\s*catch\s*\([^)]*\)\s*\{")
CPP_BEFORE_CALL = {"return", "co_return", "co_await", "co_yield", "throw", "else", "do", "case", "new", "and", "or", "not"}


@dataclass
class Symbol:
    file: PyFile | CppFile
    kind: str
    name: str  # last part of the qualified name
    qualified: str
    line: int
    end_line: int
    scope: str = ""  # C++ class or namespace written before the name of an out-of-class definition
    parent: Symbol | None = None
    bases: list[str] = field(default_factory=list)
    body: object = None  # Python syntax tree, or the C++ source range after the name
    id: str = ""
    span: tuple[int, int] = (0, 0)  # C++ source range of the whole symbol

    def code(self) -> str | None:
        """Return a hash of the code that ignores comments, layout and position."""
        if isinstance(self.file, PyFile):
            try:
                text = repr(python_code(self.body))
            except RecursionError:
                return None
        else:
            start, end = (0, len(self.file.code)) if uneven_braces(self.file) else self.span
            start += len(self.file.code[start:end]) - len(self.file.code[start:end].lstrip())
            # Spaces can have a meaning in a literal and in a preprocessor directive; elsewhere they only separate words.
            kept = {"nothing": lambda text: "", "space": lambda text: " ", "directive": lambda text: f"\n{text.rstrip()}\n"}
            text = CPP_LITERAL_OR_SPACE.sub(lambda m: kept.get(str(m.lastgroup), str)(m.group()), self.file.source[start:end])
        return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]

    def owner(self) -> Symbol | None:
        """Return the class whose members a plain call in this symbol can reach."""
        item = self.parent
        while item and item.kind != "class":
            item = item.parent
        return item


def uneven_braces(file: CppFile) -> bool:
    """Tell whether an `#if` branch opens or closes more braces than it should, so that the end of a symbol is not certain."""
    nets: list[int] = []
    ignored: list[bool] = []
    position = 0
    for match in CPP_CONDITIONAL.finditer(file.source):
        word, condition = match.groups()
        if nets:
            text = file.code[position:match.start()]
            nets[-1] += text.count("{") - text.count("}")
        position = match.end()
        if word.startswith("if"):
            nets.append(0)
            # Only the usual `extern "C" {` depends on this macro.
            ignored.append("__cplusplus" in condition)
        elif nets:
            if nets[-1] and not ignored[-1]:
                return True
            nets[-1] = 0
            if word == "endif":
                nets.pop()
                ignored.pop()
    return False


def python_code(item: object) -> object:
    """Return the content of a syntax tree. Empty fields are left out, because they differ between Python versions."""
    if isinstance(item, ast.AST):
        return [type(item).__name__, *([name, python_code(value)] for name, value in ast.iter_fields(item)
                                       if value is not None and value != [])]
    return [python_code(value) for value in item] if isinstance(item, list) else repr(item)


def python_symbols(file: PyFile) -> list[Symbol]:
    found: list[Symbol] = []

    def visit(item: ast.AST, parent: Symbol | None) -> None:
        for child in ast.iter_child_nodes(item):
            if not isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, parent)
                continue
            is_class = isinstance(child, ast.ClassDef)
            kind = "class" if is_class else "method" if parent and parent.kind == "class" else "function"
            symbol = Symbol(file, kind, child.name, f"{parent.qualified}.{child.name}" if parent else child.name,
                            child.lineno, child.end_lineno or child.lineno, parent=parent, body=child,
                            bases=[file.full_name(base) for base in child.bases] if is_class else [])
            found.append(symbol)
            visit(child, symbol)

    visit(file.tree, None)
    return found


def without_templates(text: str) -> str:
    """Blank template arguments and attributes, and keep every offset."""
    text = re.sub(r"\[\[.*?\]\]", lambda m: blank(m.group()), text, flags=re.DOTALL)
    while (shorter := re.sub(r"<[^<>]*>", lambda m: blank(m.group()), text)) != text:
        text = shorter
    return text


def cpp_symbols(file: CppFile) -> list[Symbol]:
    code = file.code
    functions = {(start, end): function for _, start, end, function in file.functions}
    blocks: dict[int, tuple[str, int]] = {}
    for header, start, end, _ in file.blocks:
        # A brace initializer before a constructor body starts at the same header; the body ends last.
        if start not in blocks or end > blocks[start][1]:
            blocks[start] = header, end

    found: list[Symbol] = []
    classes: list[tuple[int, int, Symbol]] = []
    stack: list[tuple[int, Symbol | None]] = []
    for start, (header, end) in sorted(blocks.items(), key=lambda item: (item[0], -item[1][1])):
        while stack and stack[-1][0] <= start:
            stack.pop()
        outer = stack[-1][1] if stack else None
        prefix = "".join(name + "::" for first, last, name in file.namespaces if first <= start < last)
        if outer:
            prefix = outer.qualified + "::"
        symbol = None
        declared = CPP_CLASS.search(without_templates(header).rstrip())
        if declared:
            scope, name, bases = declared.groups()
            symbol = Symbol(file, "class", name, prefix + re.sub(r"\s", "", scope) + name,
                            find_line(code, start + declared.start(2)), find_line(code, end - 1), parent=outer,
                            bases=[base for base in cpp_bases(bases or "") if base], span=(start, end))
            classes.append((start, end, symbol))
        elif not stack or outer and outer.kind == "class":
            function = functions.get((start, end))
            pattern = CPP_OPERATOR.pattern if CPP_OPERATOR.search(header) else \
                rf"(?:~\s*)?\b{function.name}(?=\s*\()" if function else None
            named = re.search(rf"{CPP_SCOPE}({pattern})", header) if pattern else None
            while re.search(r"\btry\b", header) and (handler := CPP_CATCH.match(code, end)) \
                    and (last := closing(code, handler.end() - 1)) > 0:
                end = last + 1
            if named:
                name = re.sub(r"\s+", " ", named.group(2)).replace("~ ", "~")
                if name.isupper():
                    # A test macro names its function with the arguments.
                    name += f"({', '.join(function.parameters)})"
                scope = re.sub(r"\s|<[^<>]*>", "", named.group(1)).removesuffix("::")
                symbol = Symbol(file, "method" if outer else "function", name,
                                prefix + (scope + "::" if scope else "") + name,
                                find_line(code, start + named.start(2)), find_line(code, end - 1), scope=scope,
                                parent=outer, body=(start + named.end(), end), span=(start, end))
        if symbol:
            found.append(symbol)
        stack.append((end, symbol))
    for match in re.finditer(r"=\s*0\s*;", code):
        begin = max(code.rfind(mark, 0, match.start()) for mark in ";{}")
        # A brace after `=` is a default argument, not the end of the statement before.
        while begin > 0 and code[begin] == "}" and (first := code.rfind("{", 0, begin)) > 0 \
                and re.search(r"=\s*$", code[max(0, first - 20):first]):
            begin = max(code.rfind(mark, 0, first) for mark in ";{}")
        declared = code[begin + 1:match.start()]
        if not re.search(r"\b(?:virtual|override|final)\b", declared):
            continue
        named = re.search(rf"({CPP_OPERATOR.pattern}|(?:~\s*)?\b\w+)\s*\(", without_templates(declared))
        around = [item for item in classes if item[0] <= match.start() < item[1]]
        if named and around:
            outer = max(around, key=lambda item: item[0])[2]
            name = re.sub(r"\s+", " ", named.group(1)).replace("~ ", "~")
            position = begin + named.end(1)
            found.append(Symbol(file, "method", name, f"{outer.qualified}::{name}", find_line(code, position),
                                find_line(code, match.end() - 1), parent=outer, body=(match.end(), match.end()),
                                span=(begin + 1, match.end())))
    return found


class SymbolIndex:
    def __init__(self, root: Path, python: list[PyFile], cpp: list[CppFile]) -> None:
        self.root = root
        self.symbols = [symbol for file in python for symbol in python_symbols(file)]
        self.symbols += [symbol for file in cpp for symbol in cpp_symbols(file)]
        self.symbols.sort(key=lambda item: (item.file.path.relative_to(root).as_posix(), item.line))
        used: Counter[str] = Counter()
        self.named: dict[str, list[Symbol]] = {}
        for symbol in self.symbols:
            symbol.id = f"{symbol.file.path.relative_to(root).as_posix()}::{symbol.qualified}"
            used[symbol.id] += 1
            if used[symbol.id] > 1:
                symbol.id += f"#{used[symbol.id]}"
            self.named.setdefault(symbol.name, []).append(symbol)
        for symbol in self.symbols:
            if symbol.scope and (owner := self.cpp_class(symbol.file, symbol.qualified.rsplit("::", 1)[0], symbol.scope)):
                symbol.parent, symbol.kind = owner, "method"
        self.members: dict[tuple[str, str], list[Symbol]] = {}
        for symbol in self.symbols:
            if symbol.parent:
                self.members.setdefault((symbol.parent.id, symbol.name), []).append(symbol)
        self.bases = {symbol.id: [self.base(symbol, base) for base in symbol.bases]
                      for symbol in self.symbols if symbol.kind == "class"}

    def only(self, found: list[Symbol], file: PyFile | CppFile, qualified: bool) -> Symbol | None:
        """Return the one candidate; the same file wins, then the included files, the package, and the workspace.

        A name without its namespace or package says nothing about other packages.
        """
        package = [s for s in found if s.file.package == file.package]
        included = [s for s in package if isinstance(file, CppFile) and file.sees(s.file)]
        # The definition can be in test code, which is not read.
        others = [] if isinstance(file, CppFile) and file.unread else [package, found if qualified else []]
        for group in ([s for s in found if s.file is file], included, *others):
            if group:
                return group[0] if len(group) == 1 else None
        return None

    def cpp_class(self, file: CppFile, *names: str) -> Symbol | None:
        """Return the class for the first name that matches; a name can leave out its outer namespaces."""
        for name in names:
            found = [s for s in self.named.get(name.split("::")[-1], ()) if s.kind == "class" and isinstance(s.file, CppFile)
                     and f"::{s.qualified}".endswith(f"::{name}")]
            if found:
                return self.only(found, file, "::" in name)
        return None

    def python_name(self, file: PyFile, full: str) -> Symbol | None:
        """Return the symbol that `module.Class.method` or a name in the same file refers to."""
        parts = full.split(".")
        found = []
        for symbol in self.named.get(parts[-1], ()):
            depth = symbol.qualified.count(".") + 1
            if not isinstance(symbol.file, PyFile) or parts[-depth:] != symbol.qualified.split("."):
                continue
            module = "/".join(parts[:-depth])
            path = symbol.file.path.with_suffix("").as_posix().removesuffix("/__init__")
            if path.endswith("/" + module) if module else symbol.file is file:
                found.append(symbol)
        return self.only(found, file, len(parts) > 2)

    def base(self, symbol: Symbol, name: str) -> Symbol | None:
        found = self.python_name(symbol.file, name) if isinstance(symbol.file, PyFile) else self.cpp_class(symbol.file, name)
        return found if found is not symbol else None

    def member(self, owner: Symbol | None, name: str) -> tuple[bool, Symbol | None]:
        """Look for a method in a class and then in its bases. Return (found, the method if there is only one)."""
        pending, seen = [owner], set()
        while pending:
            current = pending.pop(0)
            if current is None or current.id in seen:
                continue
            seen.add(current.id)
            if found := self.members.get((current.id, name)):
                return True, found[0] if len(found) == 1 else None
            pending.extend(self.bases.get(current.id, ()))
        return False, None

    def python_calls(self, symbol: Symbol):
        """Yield (name, line, called symbol or None) for each call in a Python function."""
        function = symbol.body
        local = {item.arg for item in ast.walk(function.args) if isinstance(item, ast.arg)}
        pending, calls = list(function.body), []
        while pending:
            item = pending.pop()
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
                local.add(item.id)
            elif isinstance(item, ast.Call):
                calls.append(item)
            pending.extend(ast.iter_child_nodes(item))
        for call in calls:
            text = dotted(call.func)
            receiver, _, name = text.rpartition(".")
            line = call.lineno
            if receiver in {"self", "cls", "super()"}:
                owner = symbol.owner()
                if receiver == "super()" and owner:
                    results = [self.member(base, name) for base in self.bases[owner.id]]
                    yield name, line, next((found for known, found in results if known), None)
                else:
                    yield name, line, self.member(owner, name)[1]
            elif text.split(".")[0] in local:
                yield name, line, None
            elif nested := [] if receiver else self.members.get((symbol.id, name)):
                yield name, line, nested[0] if len(nested) == 1 else None
            else:
                yield name, line, self.python_name(symbol.file, symbol.file.full_name(call.func))

    def cpp_calls(self, symbol: Symbol):
        """Yield (name, line, called symbol or None) for each call in a C++ function."""
        start, end = symbol.body
        code = symbol.file.code[start:end]
        for match in CPP_CREATED.finditer(code):
            name = match.group(1) or match.group(2)
            yield name.split("::")[-1], find_line(symbol.file.code, start + match.start()), self.cpp_class(symbol.file, name)
        for match in CPP_CALL.finditer(code):
            receiver, access, name = match.groups()
            if name not in self.named:
                continue
            line = find_line(symbol.file.code, start + match.start(3))
            before = code[max(0, match.start() - 60):match.start()].rstrip()
            word = re.search(r"\w+$", before)
            if word and word.group() not in CPP_BEFORE_CALL:
                continue  # A variable declaration, such as `Type name(value)`.
            if before.endswith((".", "->")) or access in {".", "->"} and receiver != "this":
                yield name, line, None
                continue
            candidates = [s for s in self.named[name] if isinstance(s.file, CppFile)]
            if access == "::":
                owner = self.cpp_class(symbol.file, str(receiver))
                known, found = self.member(owner, name)
                functions = [s for s in candidates if s.kind == "function" and f"::{s.qualified}".endswith(f"::{receiver}::{name}")]
                if known or functions:
                    yield name, line, found if known else self.only(functions, symbol.file, True)
                continue
            known, found = self.member(symbol.owner(), name)
            if not known and receiver != "this":
                found = self.cpp_class(symbol.file, name) or \
                    self.only([s for s in candidates if s.kind == "function"], symbol.file, False)
            yield name, line, found

    def records(self, node_ids: dict[tuple, str]) -> list[dict[str, object]]:
        records = []
        for symbol in self.symbols:
            calls: set[str] = set()
            unresolved: dict[str, int] = {}
            if symbol.kind != "class":
                find = self.python_calls if isinstance(symbol.file, PyFile) else self.cpp_calls
                for name, line, found in find(symbol):
                    if found:
                        calls.add(found.id)
                    elif name in self.named:
                        unresolved[name] = min(line, unresolved.get(name, line))
            records.append({
                "id": symbol.id, "name": symbol.qualified, "kind": symbol.kind, "package": symbol.file.package,
                "parent": symbol.parent.id if symbol.parent else None,
                "node": node_ids.get((symbol.file.path, symbol.name)) if symbol.kind == "class" else None,
                "bases": [{"name": name, "symbol": found.id if found else None}
                          for name, found in zip(symbol.bases, self.bases.get(symbol.id, ()))],
                "calls": sorted(calls), "description": None,
                "unresolved_calls": [{"name": name, "evidence": evidence(symbol.file.path, self.root, line)}
                                     for name, line in sorted(unresolved.items())],
                "end_line": symbol.end_line, "code": symbol.code(), "evidence": evidence(symbol.file.path, self.root, symbol.line)})
        return records


def describe(symbols: list[dict[str, object]], descriptions: dict[str, str]) -> list[str]:
    """Add the model-written descriptions. Return the ids that name no symbol of this map."""
    known = {str(symbol["id"]) for symbol in symbols}
    for symbol in symbols:
        if text := descriptions.get(str(symbol["id"])):
            symbol["description"] = {"text": text, "provenance": "model inferred"}
    return sorted(set(descriptions) - known)


def reusable(symbols: list[dict[str, object]], earlier: list[dict[str, object]]) -> dict[str, str]:
    """Return the descriptions of an earlier map, by id, for the symbols whose code is the same."""
    def key(symbol: dict[str, object]) -> tuple[str, object]:
        # The number of an overload depends on the code before it.
        return re.sub(r"#\d+$", "", str(symbol["id"])), symbol["code"]

    texts = {key(symbol): symbol["description"]["text"] for symbol in earlier if symbol["description"] and symbol["code"]}
    return {str(symbol["id"]): texts[key(symbol)] for symbol in symbols if key(symbol) in texts}


def undescribed(symbols: list[dict[str, object]]) -> list[dict[str, object]]:
    """Return what an agent needs to describe each symbol that has no description."""
    return [{"id": symbol["id"], "kind": symbol["kind"], "name": symbol["name"], "path": symbol["evidence"]["path"],
             "line": symbol["evidence"]["line"], "end_line": symbol["end_line"]}
            for symbol in symbols if symbol["description"] is None]
