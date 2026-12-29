import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
FIXTURE = SKILL_ROOT / "fixtures" / "launch_ws"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import build_static_map as builder  # noqa: E402


def extract_file(name, text):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / name
        path.write_text(text)
        return builder.extract(Path(directory))


def extract_files(files):
    with tempfile.TemporaryDirectory() as directory:
        for name, text in files.items():
            path = Path(directory) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return builder.extract(Path(directory))


def run(*arguments):
    return subprocess.run([sys.executable, str(SKILL_ROOT / "scripts" / "build_static_map.py"), *map(str, arguments)],
                          capture_output=True, text=True)


def embedded(page):
    return json.loads(page.read_text().split('type="application/json">', 1)[1].split("</script>", 1)[0])


class SymbolIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = builder.extract(FIXTURE)
        cls.symbols = {s["id"].removeprefix("src/"): s for s in cls.graph["symbols"]}

    def test_every_function_and_class_is_indexed_with_its_location(self):
        found = {(key, s["kind"], s["evidence"]["line"]) for key, s in self.symbols.items()}
        self.assertEqual({item for item in found if not item[0].startswith("bringup/")}, {
            ("camera/include/camera/camera.hpp::camera::Camera", "class", 6),
            ("camera/include/camera/camera.hpp::camera::Camera::rate", "method", 10),
            ("camera/src/calibrate.cpp::main", "function", 1),
            ("camera/src/camera.cpp::camera::Camera::Camera", "method", 14),
            ("camera/src/camera.cpp::camera::Camera::capture", "method", 21),
            ("camera/src/camera.cpp::camera::clamp_rate", "function", 6),
            ("camera/src/main.cpp::main", "function", 3),
            ("viewer/viewer/app.py::main", "function", 6),
            ("viewer/viewer/window.py::Window", "class", 5),
            ("viewer/viewer/window.py::Window.__init__", "method", 6),
            ("viewer/viewer/window.py::Window.scale", "method", 13),
            ("viewer/viewer/window.py::Window.show", "method", 10)})

    def test_relationships_name_other_symbols(self):
        camera = "src/camera/include/camera/camera.hpp::camera::Camera"
        constructor = self.symbols["camera/src/camera.cpp::camera::Camera::Camera"]
        self.assertEqual(constructor["parent"], camera)
        self.assertEqual(constructor["calls"], ["src/camera/src/camera.cpp::camera::Camera::capture",
                                                "src/camera/src/camera.cpp::camera::clamp_rate"])
        self.assertEqual(self.symbols["camera/src/camera.cpp::camera::Camera::capture"]["calls"], [camera + "::rate"])
        self.assertEqual(self.symbols["camera/src/main.cpp::main"]["calls"], [camera])
        self.assertEqual(self.symbols["viewer/viewer/window.py::Window.show"]["calls"],
                         ["src/viewer/viewer/window.py::Window.scale"])
        self.assertEqual(self.symbols["viewer/viewer/app.py::main"]["calls"], ["src/viewer/viewer/window.py::Window"])
        window = self.symbols["viewer/viewer/window.py::Window"]
        self.assertEqual((window["node"], window["bases"]), ("viewer/Window", [{"name": "rclpy.Node", "symbol": None}]))
        self.assertEqual(self.symbols["camera/include/camera/camera.hpp::camera::Camera"]["node"], "camera/Camera")

    def test_cpp_constructs(self):
        graph = extract_file("a.cpp", """
namespace a::b {
template <typename T> struct Box : Base<T> {
  Box() : items_{1, 2}, run_([this]() { if (x) { go(); } }) { start(); }
  ~Box() { stop(); }
  bool operator==(const Box & o) const { return true; }
  void operator()(int x) { while (x) { x--; } }
  struct Inner { int size() const { return 1; } };
};
template <> struct Box<int> { void only() {} };
union Raw { int bits() { return 1; } };
template <> struct other::Adapter<int, a::X> { void convert() {} };
enum class Color { red };
}
static const int table[] = {1, 2};
auto later = [](int x) { return x; };
#define NOPE(x) void nope() { x(); }
TEST(Suite, first) { EXPECT_TRUE(true); }
TEST(Suite, second) { for (int i = 0; i < 3; i++) { } }
extern "C" { void c_entry(void) { try { } catch (...) { } } }
""")
        self.assertEqual([s["name"] for s in graph["symbols"]], [
            "a::b::Box", "a::b::Box::Box", "a::b::Box::~Box", "a::b::Box::operator==", "a::b::Box::operator()",
            "a::b::Box::Inner", "a::b::Box::Inner::size", "a::b::Box", "a::b::Box::only",
            "a::b::Raw", "a::b::Raw::bits", "a::b::other::Adapter", "a::b::other::Adapter::convert",
            "TEST(Suite, first)", "TEST(Suite, second)", "c_entry"])
        self.assertEqual(len({s["id"] for s in graph["symbols"]}), 16)

    def test_pure_virtual_functions_are_indexed(self):
        graph = extract_file("a.hpp", """
namespace n {
class Planner {
  virtual ~Planner() = default;
  virtual std::function<void(int)> plan(
    const Pose & start, int limit = 3) const = 0;
  virtual void fill(std::vector<int> v = {}) = 0;
  void stop() override = 0;
  void run() { plan(1); int left = 0; }
  struct Inner { virtual bool operator()(int x) = 0; };
};
}
""")
        found = {s["name"]: s for s in graph["symbols"]}
        self.assertEqual(sorted(found), ["n::Planner", "n::Planner::Inner", "n::Planner::Inner::operator()",
                                         "n::Planner::fill", "n::Planner::plan", "n::Planner::run", "n::Planner::stop"])
        plan = found["n::Planner::plan"]
        self.assertEqual((plan["kind"], plan["parent"], plan["evidence"]["line"], plan["end_line"]),
                         ("method", found["n::Planner"]["id"], 5, 6))
        self.assertEqual(found["n::Planner::run"]["calls"], [plan["id"]])

    def test_uncertain_calls_are_not_linked(self):
        graph = extract_file("a.py", """
class A:
    def go(self): pass
class B:
    def go(self): pass
def use(thing, helper):
    thing.go()
    helper()
def helper():
    def inner(): pass
    inner()
""")
        use, = [s for s in graph["symbols"] if s["name"] == "use"]
        self.assertEqual((use["calls"], use["unresolved_calls"]), ([], [
            {"name": "go", "evidence": {"path": "a.py", "line": 7}}, {"name": "helper", "evidence": {"path": "a.py", "line": 8}}]))
        helper, = [s for s in graph["symbols"] if s["name"] == "helper"]
        self.assertEqual(helper["calls"], ["a.py::helper.inner"])

    def test_same_name_in_another_package_is_not_a_link(self):
        graph = extract_files({
            "a/package.xml": "<package><name>a</name></package>", "b/package.xml": "<package><name>b</name></package>",
            "a/a.cpp": "void use() { now(); b::later(); }", "b/b.cpp": "void now() {} namespace b { void later() {} }",
            "a/a/m.py": "from utils import helper\nfrom b.utils import other\ndef run():\n    helper()\n    other()\n",
            "b/b/utils.py": "def helper(): pass\ndef other(): pass\n"})
        calls = {s["name"]: (s["calls"], [c["name"] for c in s["unresolved_calls"]]) for s in graph["symbols"]}
        self.assertEqual(calls["use"], (["b/b.cpp::b::later"], ["now"]))
        self.assertEqual(calls["run"], (["b/b/utils.py::other"], ["helper"]))


class DescriptionTests(unittest.TestCase):
    def test_agent_describes_symbols_in_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            page, todo = Path(directory) / "map.html", Path(directory) / "todo.json"
            result = run(FIXTURE, page, "--undescribed", todo)
            self.assertEqual(result.returncode, 0, result.stderr)
            pending = json.loads(todo.read_text())
            count = len(pending)
            self.assertIn(f"{count} of {count} symbols have no description", result.stdout)
            window, = [s for s in pending if s["name"] == "Window"]
            self.assertEqual((window["path"], window["line"], window["end_line"]), ("src/viewer/viewer/window.py", 5, 14))

            plain = page.read_text()
            text = "Shows <b>images</b></script><style>body{display:none}</style>"
            batches = [Path(directory) / name for name in ("a.json", "b.json")]
            batches[0].write_text(json.dumps({window["id"]: text, "gone.py::old": "Old."}))
            batches[1].write_text(json.dumps({pending[0]["id"]: "First."}))
            result = run(FIXTURE, page, "--undescribed", todo, "--descriptions", *batches)
            self.assertIn(f"{count - 2} of {count} symbols have no description", result.stdout)
            self.assertIn("gone.py::old", result.stderr)
            self.assertEqual(len(json.loads(todo.read_text())), count - 2)
            symbols = {s["id"]: s for s in embedded(page)["symbols"]}
            self.assertEqual(symbols[window["id"]]["description"], {"text": text, "provenance": "model inferred"})
            self.assertEqual(sum(s["description"] is None for s in symbols.values()), count - 2)

            def presentation(source):
                before, rest = source.split('type="application/json">', 1)
                return re.sub(r"\d+ without a description", "", before + rest.split("</script>", 1)[1])
            self.assertEqual(presentation(plain), presentation(page.read_text()))

    def test_invalid_description_file_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            page, batch = Path(directory) / "map.html", Path(directory) / "a.json"
            for content in ("{", "[]", '{"a": 1}', '{"a": " "}'):
                batch.write_text(content)
                result = run(FIXTURE, page, "--descriptions", batch)
                self.assertEqual(result.returncode, 2, content)
                self.assertIn("a.json", result.stderr)
                self.assertFalse(page.exists())


if __name__ == "__main__":
    unittest.main()
