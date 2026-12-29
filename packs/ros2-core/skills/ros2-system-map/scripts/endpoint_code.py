"""Link each endpoint to the code that handles its data, or that sends data through it."""

from __future__ import annotations

import ast
import re
from dataclasses import replace

from cpp_source import ACTIONS, CPP_QUALIFIER, IMAGE_FUNCTIONS, IMAGE_METHODS, CppFile, arguments, closing, find_line
from python_source import PyFile, dotted, own_statements
from ros_source import ROLES, ClassGraph, Endpoint, evidence
from symbol_index import Symbol, SymbolIndex


CREATORS = {*ROLES, *IMAGE_FUNCTIONS, *ACTIONS, *IMAGE_METHODS}
PY_CREATORS = {*ROLES, "ActionServer", "ActionClient"}
SENDERS = "publish|publishCamera|async_send_request|async_send_goal"
PY_SENDERS = {"publish", "call", "call_async", "send_goal", "send_goal_async"}
CPP_LAMBDA = re.compile(r"\[[^\[\]]*\]\s*(?:\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*)?(?:(?:mutable|noexcept)\s*)*(?:->\s*[\w:<>*&\s]+)?$")
CPP_DECLARES = r"(?<!\breturn)(?<!\bthrow)[\w>&*]\s+[&*]*{name}\s*[=;({{,)]"


class EndpointCode:
    def __init__(self, index: SymbolIndex, graph: ClassGraph) -> None:
        self.index, self.graph = index, graph
        self.functions: dict[object, list[Symbol]] = {}
        for symbol in index.symbols:
            if symbol.kind != "class":
                self.functions.setdefault(symbol.file.path, []).append(symbol)
        self.lambdas: dict[object, list[tuple[int, int, int]]] = {}
        self.files: dict[str, list[CppFile]] = {}
        for file in {id(symbol.file): symbol.file for symbol in index.symbols if isinstance(symbol.file, CppFile)}.values():
            self.files.setdefault(file.package, []).append(file)

    def of(self, item: Endpoint) -> dict[str, object]:
        """Return the callbacks of a receiving endpoint, or the places that send through a sending one.

        Only what the source proves is listed. A function without a name has the id `<function around it>::lambda@<line>:<column>`.
        """
        is_python = isinstance(item.file, PyFile)
        if item.role in {"subscriber", "server"}:
            return {"callbacks": self.python_callbacks(item) if is_python else self.cpp_callbacks(item)}
        return {"sent_at": self.python_sends(item) if is_python else self.cpp_sends(item)}

    def place(self, file: PyFile | CppFile, line: int) -> dict[str, object]:
        return evidence(file.path, self.index.root, line)

    def named(self, symbol: Symbol) -> dict[str, object]:
        return {"symbol": symbol.id, "calls": None, "evidence": self.place(symbol.file, symbol.line)}

    def unnamed(self, around: Symbol, line: int, column: int, body: object) -> dict[str, object]:
        inner = replace(around, body=body)
        find = self.index.python_calls if isinstance(around.file, PyFile) else self.index.cpp_calls
        return {"symbol": f"{around.id}::lambda@{line}:{column}", "calls": sorted({found.id for _, _, found in find(inner) if found}),
                "evidence": self.place(around.file, line)}

    # C++

    def cpp_function(self, file: CppFile, position: int) -> Symbol | None:
        return min((item for item in self.functions.get(file.path, ()) if item.span[0] <= position < item.span[1]),
                   key=lambda item: item.span[1] - item.span[0], default=None)

    def cpp_lambdas(self, file: CppFile) -> list[tuple[int, int, int]]:
        """Return (start, start of the body, end) of each lambda."""
        if file.path not in self.lambdas:
            self.lambdas[file.path] = [(start + match.start(), start + len(header), end) for header, start, end, _ in file.blocks
                                       if (match := CPP_LAMBDA.search(header))]
        return self.lambdas[file.path]

    def cpp_lambda(self, file: CppFile, around: Symbol, item: tuple[int, int, int]) -> dict[str, object]:
        return self.unnamed(around, find_line(file.code, item[0]), item[0] - file.code.rfind("\n", 0, item[0]), item[1:])

    def cpp_creation(self, item: Endpoint) -> tuple[Symbol, int, list[tuple[int, str]]] | None:
        """Return the function around the call that creates the endpoint, the start of the call, and its arguments."""
        file, around = item.file, self.cpp_function(item.file, item.position)
        call = re.compile(r"(?:\w+\s*(?:\.|->)\s*)*(\w+)\s*(?=[<(])").match(file.code, item.position)
        if not around or not call or call.group(1) not in CREATORS:
            return None  # a helper of the project; what it does with its arguments is not proved
        opening = call.end()
        if file.code[opening] == "<":
            opening = file.code.find("(", closing(file.code, opening))
        parsed = arguments(file.code, file.source, opening)
        if not parsed:
            return None
        found, position = [], opening + 1
        for text in parsed[0]:
            position = file.source.index(text, position)
            found.append((position, text))
            position += len(text)
        before = CPP_QUALIFIER.search(file.code[max(0, item.position - 200):item.position])
        return around, item.position - (len(before.group()) if before else 0), found

    def cpp_callbacks(self, item: Endpoint) -> list[dict[str, object]]:
        creation = self.cpp_creation(item)
        return [found for position, text in creation[2] if (found := self.cpp_callback(item.file, creation[0], position, text))] \
            if creation else []

    def cpp_callback(self, file: CppFile, around: Symbol, position: int, text: str, is_variable: bool = False) -> dict[str, object] | None:
        if text.startswith("["):
            found = next((item for item in self.cpp_lambdas(file) if item[0] == position), None)
            return found and self.cpp_lambda(file, around, found)
        if member := re.match(r"(?:std::bind\s*\(\s*)?&\s*((?:\w+(?:<[^<>]*>)?::)+)(\w+)\s*(?:,|$)", text):
            scope = re.sub(r"<[^<>]*>", "", member.group(1)).removesuffix("::")
            owner = self.index.cpp_class(file, scope)
            found = self.index.member(owner, member.group(2))[1] if owner else None
            return found and self.named(found)
        name = re.fullmatch(r"(?:std::bind\s*\(\s*)?&?\s*(\w+)\s*(?:,.*)?", text, re.DOTALL)
        if not name or "," in text and not text.startswith("std::bind"):
            return None
        assigned = list(re.finditer(rf"\b{name.group(1)}\s*=(?!=)\s*", file.code[around.span[0]:around.span[1]]))
        if assigned and not is_variable:
            start = around.span[0] + assigned[0].end()
            end = file.code.find(";", start)
            if file.code[start] == "[" and (found := next((item for item in self.cpp_lambdas(file) if item[0] == start), None)):
                end = found[2]
            return self.cpp_callback(file, around, start, file.source[start:end].strip(), True) if len(assigned) == 1 else None
        found = self.index.only([s for s in self.index.named.get(name.group(1), ())
                                 if s.kind == "function" and isinstance(s.file, CppFile)], file, False)
        return found and self.named(found)

    def cpp_sends(self, item: Endpoint) -> list[dict[str, object]]:
        creation, file = self.cpp_creation(item), item.file
        if not creation:
            return []
        around, start, _ = creation
        assigned = re.search(r"([\w>&*]\s+[&*]*)?\b(?:this\s*->\s*)?(?<![.>])(\w+)\s*=\s*$|\bthis\s*->\s*(\w+)\s*=\s*$",
                             file.code[max(0, start - 200):start])
        name = assigned and (assigned.group(2) or assigned.group(3)) or file.initialized_member(start)
        if not name:
            return []
        body = file.code[around.span[0]:around.span[1]]
        if assigned and (assigned.group(1) or re.search(CPP_DECLARES.format(name=name), body)):
            regions = [(file, around.span)]
        else:
            cls = file.at(file.classes, item.position)
            if not cls:
                return []
            owner = self.graph.key(file, cls)
            regions = [(other, function.span) for other in self.files.get(file.package, ()) for function in self.functions.get(other.path, ())
                       if self.graph.key(other, other.at(other.classes, function.body[0])) == owner
                       and not re.search(CPP_DECLARES.format(name=name), other.code[slice(*function.span)])]
        found, values = [], 0 if assigned else 1
        for other, (first, last) in regions:
            text = other.code[first:last]
            values += len(re.findall(rf"\b{name}\s*=(?!=)\s*(?!nullptr\b)", text))
            for match in re.finditer(rf"(?:(?<![\w.>])|(?<=this->)){name}\s*(?:\.|->)\s*(?:{SENDERS})\s*\(", text):
                found.append(self.cpp_place(other, first + match.start()))
        # With a second value, a call can send through another endpoint.
        return found if values == 1 else []

    def cpp_place(self, file: CppFile, position: int) -> dict[str, object]:
        around = self.cpp_function(file, position)
        inner = max((item for item in self.cpp_lambdas(file) if item[1] <= position < item[2]), default=None)
        return {"symbol": self.cpp_lambda(file, around, inner)["symbol"] if inner else around.id,
                "evidence": self.place(file, find_line(file.code, position))}

    # Python

    def python_function(self, item: Endpoint) -> Symbol | None:
        function = item.call[0].function
        return next((symbol for symbol in self.functions.get(item.file.path, ()) if symbol.body is function), None)

    def python_lambda(self, around: Symbol, item: ast.Lambda) -> dict[str, object]:
        body = ast.FunctionDef(name="lambda", args=item.args, body=[ast.Expr(item.body)], decorator_list=[])
        return self.unnamed(around, item.lineno, item.col_offset + 1, body)

    def python_callbacks(self, item: Endpoint) -> list[dict[str, object]]:
        call, around = item.call[0].call, self.python_function(item)
        if not around or dotted(call.func).split(".")[-1] not in PY_CREATORS:
            return []
        values = [*call.args, *(keyword.value for keyword in call.keywords)]
        return [found for value in values if (found := self.python_callback(item.file, around, value))]

    def python_callback(self, file: PyFile, around: Symbol, value: ast.expr) -> dict[str, object] | None:
        if isinstance(value, ast.Call) and file.full_name(value.func) == "functools.partial" and value.args:
            value = value.args[0]
        if isinstance(value, ast.Lambda):
            return self.python_lambda(around, value)
        receiver, _, name = dotted(value).rpartition(".") if isinstance(value, (ast.Name, ast.Attribute)) else ("?", "", "")
        if receiver == "self":
            found = self.index.member(around.owner(), name)[1]
        elif receiver:
            return None
        elif nested := self.index.members.get((around.id, name)):
            found = nested[0] if len(nested) == 1 else None
        elif any(isinstance(item, ast.Name) and item.id == name and isinstance(item.ctx, ast.Store) or isinstance(item, ast.arg) and item.arg == name
                 for item in ast.walk(around.body)):
            return None
        else:
            found = self.index.python_name(file, file.full_name(value))
        return self.named(found) if found and found.kind != "class" else None

    def python_sends(self, item: Endpoint) -> list[dict[str, object]]:
        call, around = item.call[0].call, self.python_function(item)
        if not around or dotted(call.func).split(".")[-1] not in PY_CREATORS:
            return []
        targets = [ast.unparse(target) for each in own_statements(around.body) if isinstance(each, (ast.Assign, ast.AnnAssign))
                   and each.value is call for target in (each.targets if isinstance(each, ast.Assign) else [each.target])]
        if len(targets) != 1 or not re.fullmatch(r"(?:self\.)?\w+", targets[0]):
            return []
        name, owner = targets[0], around.owner()
        if name.startswith("self."):
            functions = [symbol for symbol in self.functions[item.file.path] if owner and symbol.owner() is owner]
        else:
            functions = [symbol for symbol in self.functions[item.file.path] if symbol is around or symbol.parent is around
                         and not any(isinstance(each, ast.arg) and each.arg == name for each in ast.walk(symbol.body))]
        found, values = [], 0
        for symbol in functions:
            for each, inner in self.python_nodes(symbol):
                if isinstance(each, (ast.Assign, ast.AnnAssign)) and each.value and not (
                        isinstance(each.value, ast.Constant) and each.value.value is None):
                    values += name in {ast.unparse(target) for target in (each.targets if isinstance(each, ast.Assign) else [each.target])}
                if isinstance(each, ast.Call) and isinstance(each.func, ast.Attribute) and each.func.attr in PY_SENDERS \
                        and ast.unparse(each.func.value) == name:
                    found.append({"symbol": self.python_lambda(symbol, inner)["symbol"] if inner else symbol.id,
                                  "evidence": self.place(item.file, each.lineno)})
        return sorted(found, key=lambda place: place["evidence"]["line"]) if values == 1 else []

    def python_nodes(self, symbol: Symbol):
        """Yield (syntax tree node, the lambda around it or None) for one function."""
        for each in own_statements(symbol.body):
            yield each, None
            if isinstance(each, ast.Lambda):
                yield from ((child, each) for child in ast.walk(each.body))
