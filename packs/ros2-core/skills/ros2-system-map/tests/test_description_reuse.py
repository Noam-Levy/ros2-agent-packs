import json
import sys
import tempfile
import unittest
from pathlib import Path


sys.path[:0] = [str(Path(__file__).parents[1] / "scripts"), str(Path(__file__).parent)]

from test_symbol_index import embedded, run  # noqa: E402


CPP = """// A comment.
#include <string>
int half(int x) { return x / 2; }
int twice(int x)
{
  // Doubles it.
  return x * 2;
}
int twice(float x) { return x * 2; }
class Shape {
public:
  virtual int area(int scale) const = 0;
  const char * name() { return "a b"; }
};
"""
PYTHON = '''import os
def load(path):
    """Read it."""
    return os.stat(path)
class Store:
    size = 1
    @property
    def full(self):
        return self.size > 3
'''


class ReuseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "ws"
        self.root.mkdir()
        self.page, self.todo, self.batch = (Path(directory.name) / name for name in ("map.html", "todo.json", "batch.json"))
        self.write(CPP, PYTHON)
        self.build("--undescribed", self.todo)
        self.batch.write_text(json.dumps({item["id"]: f"About {item['id']}." for item in json.loads(self.todo.read_text())}))
        self.build("--descriptions", self.batch)

    def write(self, cpp, python):
        (self.root / "a.cpp").write_text(cpp)
        (self.root / "b.py").write_text(python)

    def build(self, *arguments):
        result = run(self.root, self.page, *arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def changed(self, cpp=CPP, python=PYTHON):
        """Return the symbols that need a description after the source changes."""
        self.write(cpp, python)
        before = self.page.read_bytes()
        self.build("--earlier", self.page, "--undescribed", self.todo)
        for symbol in embedded(self.page)["symbols"]:
            if symbol["description"]:
                self.assertEqual(symbol["description"]["provenance"], "model inferred")
        self.page.write_bytes(before)
        return [item["id"] for item in json.loads(self.todo.read_text())]

    def test_unchanged_source_needs_no_new_description(self):
        before = embedded(self.page)
        result = self.build("--earlier", self.page, "--undescribed", self.todo)
        self.assertEqual(json.loads(self.todo.read_text()), [])
        self.assertIn("9 descriptions reused", result.stdout)
        after = embedded(self.page)
        self.assertEqual(after.pop("comparison")["changes"], [])
        self.assertEqual({**after, "revision": before["revision"]}, before)

    def test_comments_layout_and_moved_lines_are_not_a_change(self):
        cpp = CPP.replace("  // Doubles it.\n", "\n\n").replace("return x * 2", "return   x * 2 /* two */")
        cpp = cpp.replace("#include <string>", "#include <string>\n#include <vector>\nint added;")
        python = PYTHON.replace("import os", "import os\n\n# Text\n").replace("size = 1", "size  =  1  # one")
        self.assertEqual(self.changed(cpp, python), [])

    def test_only_changed_and_new_symbols_need_a_description(self):
        for old, new, expected in (
                ("x / 2", "x / 3", ["a.cpp::half"]), ("half(int x)", "half(long x)", ["a.cpp::half"]),
                ('"a b"', '"a  b"', ["a.cpp::Shape", "a.cpp::Shape::name"]),
                ("int scale", "long scale", ["a.cpp::Shape", "a.cpp::Shape::area"]),
                ("class Shape", "class Shape : public Base", ["a.cpp::Shape"]),
                ("int half", "#define A 1\nint fresh() { return 1; }\nint half", ["a.cpp::fresh"]),
                ("int twice(int x)", "int twice(char x) { return 0; }\nint twice(int x)", ["a.cpp::twice"]),
                ("x / 2;", "\n#define F (x)\nx / 2;", ["a.cpp::half"]), ("int half", "int renamed", ["a.cpp::renamed"])):
            with self.subTest(new):
                self.assertEqual(self.changed(cpp=CPP.replace(old, new, 1)), expected)
        for old, new, expected in (
                ("> 3", "> 4", ["b.py::Store", "b.py::Store.full"]), ("Read it", "Read all", ["b.py::load"]),
                ("@property", "@cached_property", ["b.py::Store", "b.py::Store.full"]), ("(path):", "(path=None):", ["b.py::load"]),
                ("size = 1", "size = True", ["b.py::Store"])):
            with self.subTest(new):
                self.assertEqual(self.changed(python=PYTHON.replace(old, new, 1)), expected)

    def test_code_that_brace_matching_ends_too_early(self):
        for text, old, new in (
                ("void f() try { a(); } catch (int) { b(); } catch (...) { stop(); }\n", "stop", "launch"),
                ("struct S { S() : x_(1) try { a(); } catch (...) { stop(); } int x_; };\n", "stop", "launch"),
                ("void f() { if (a) {\n#ifdef A\n  x(); }\n#else\n  y(); }\n#endif\n  go(); }\nvoid g() { }\n", "go()", "halt()")):
            with self.subTest(text):
                self.write(text, "")
                self.build("--undescribed", self.todo)
                ids = [item["id"] for item in json.loads(self.todo.read_text())]
                self.batch.write_text(json.dumps({key: "Text." for key in ids}))
                self.build("--descriptions", self.batch)
                self.assertEqual(self.changed(text, ""), [])
                self.assertIn(ids[0], self.changed(text.replace(old, new), ""))

    def test_overloads_keep_their_own_description(self):
        first, second = "int twice(int x)\n{\n  // Doubles it.\n  return x * 2;\n}\n", "int twice(float x) { return x * 2; }\n"
        self.write(CPP.replace(first + second, second + first), PYTHON)
        self.build("--earlier", self.page)
        texts = {s["evidence"]["line"]: s["description"]["text"] for s in embedded(self.page)["symbols"] if s["name"] == "twice"}
        self.assertEqual(texts, {4: "About a.cpp::twice#2.", 5: "About a.cpp::twice."})

    def test_a_new_description_replaces_a_reused_one(self):
        self.batch.write_text(json.dumps({"a.cpp::half": "New."}))
        self.build("--earlier", self.page, "--descriptions", self.batch)
        texts = {s["id"]: s["description"]["text"] for s in embedded(self.page)["symbols"]}
        self.assertEqual((texts["a.cpp::half"], texts["b.py::load"]), ("New.", "About b.py::load."))

    def test_an_earlier_page_that_cannot_be_used_is_refused(self):
        page, graph = self.page.read_text(), embedded(self.page)
        start, end = page.index('type="application/json">') + 24, page.index("</script>", page.index('type="application/json">'))
        old_symbols = [{key: value for key, value in symbol.items() if key != "code"} for symbol in graph["symbols"]]
        old = [{**graph, "symbols": old_symbols}, {key: value for key, value in graph.items() if key != "symbols"}]
        earlier = self.root.parent / "earlier.html"
        for content, message in [("<html>", "not a system map"), (page[:start] + "{" + page[end:], "not a system map"),
                                 (page[:start] + "[1]" + page[end:], "not a system map"), (b"\xff\xfe", "cannot read"),
                                 (page[:start] + '{"schema_version": 3, "symbols": [1]}' + page[end:], "not a system map"),
                                 *((page[:start] + json.dumps(item) + page[end:], "older version") for item in old), (None, "cannot read")]:
            with self.subTest(str(content)[-20:], message=message):
                earlier.unlink(missing_ok=True)
                if content is not None:
                    earlier.write_bytes(content if isinstance(content, bytes) else content.encode())
                result = run(self.root, self.root / "new.html", "--earlier", earlier)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertIn("earlier.html", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((self.root / "new.html").exists())


if __name__ == "__main__":
    unittest.main()
