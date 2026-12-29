"""Run the command on valid source trees that contain unusual files."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "scripts" / "build_static_map.py"
NODE = """from rclpy.node import Node
class {0}(Node):
    def f(self): self.create_publisher(M, {1}, 10)
"""


def run_map(files, prepare=lambda root: None):
    """Return the graph in the page that the command writes, and what it printed as warnings."""
    with tempfile.TemporaryDirectory() as directory:
        root, page = Path(directory, "ws"), Path(directory, "map.html")
        for name, content in files.items():
            path = root / os.fsdecode(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
        prepare(root)
        done = subprocess.run([sys.executable, "-B", str(SCRIPT), str(root), str(page)], capture_output=True, text=True)
        if done.returncode:
            raise AssertionError(done.stderr)
        data = re.search(r'type="application/json">(.*?)</script>', page.read_text(encoding="utf-8"), re.S)
        return json.loads(data.group(1)), done.stderr


class UnusualFileTests(unittest.TestCase):
    def test_file_name_that_is_not_utf8(self):
        try:
            graph, _ = run_map({b"caf\xe9.py": NODE.format("A", "'/a'")})
        except OSError as error:
            self.skipTest(f"this file system refuses the name: {error}")
        self.assertEqual([node["name"] for node in graph["nodes"]], ["A"])

    def test_topic_name_with_a_lone_surrogate(self):
        graph, _ = run_map({"a.py": NODE.format("A", r"'/a\ud800'")})
        self.assertEqual([item["name"] for item in graph["endpoints"]], ["/a\ud800"])

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0, "this user can read every file")
    def test_files_without_read_permission_are_skipped_with_a_warning(self):
        locked = ["closed.py", "launch/closed.launch.xml", "CMakeLists.txt"]
        files = {"package.xml": "<package><name>p</name></package>", "open.py": NODE.format("A", "'/a'"),
                 **{name: "" for name in locked}}
        graph, warnings = run_map(files, lambda root: [(root / name).chmod(0) for name in locked])
        self.assertEqual([node["name"] for node in graph["nodes"]], ["A"])
        for name in locked:
            self.assertIn(name, warnings)

    def test_manifest_with_a_multi_byte_encoding(self):
        manifest = '<?xml version="1.0" encoding="gb2312"?><package><name>p</name><author>\u674e</author></package>'
        graph, _ = run_map({"package.xml": manifest.encode("gb2312"), "a.py": NODE.format("A", "'/a'")})
        self.assertEqual(graph["packages"], ["p"])


class DisabledCodeTests(unittest.TestCase):
    def test_only_code_that_the_preprocessor_keeps_is_read(self):
        graph, _ = run_map({"a.cpp": """class A : public rclcpp::Node { A() {
#if 0
  create_publisher<M>("dead", 10);
# if FEATURE
  create_publisher<M>("dead_nested", 10);
# else
  create_publisher<M>("dead_nested_else", 10);
# endif
#else
  create_publisher<M>("live_else", 10);
#endif
#if 1
  create_publisher<M>("live", 10);
#else
  create_publisher<M>("dead_else", 10);
#endif
#ifdef FEATURE
  create_publisher<M>("either", 10);
#else
  create_publisher<M>("or", 10);
#endif
} };"""})
        self.assertEqual(sorted(item["name"] for item in graph["endpoints"]), ["either", "live", "live_else", "or"])
        self.assertEqual({item["name"]: item["evidence"]["line"] for item in graph["endpoints"]}["live"], 13)


if __name__ == "__main__":
    unittest.main()
