import importlib.util
import json
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
SCRIPT = SKILL_ROOT / "scripts" / "build_static_map.py"
FIXTURE = SKILL_ROOT / "fixtures" / "tiny_ws"
spec = importlib.util.spec_from_file_location("build_static_map", SCRIPT)
builder = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(builder)


class StaticMapTests(unittest.TestCase):
    def test_cpp_and_python_fixture_builds_expected_topic_graph(self):
        graph = builder.extract(FIXTURE)

        self.assertEqual(graph["packages"], ["listener", "talker"])
        self.assertEqual([node["id"] for node in graph["nodes"]], ["listener/Listener", "talker/Talker"])
        self.assertEqual(len(graph["endpoints"]), 2)
        self.assertEqual(graph["connections"][0]["topic"], "/chatter")
        self.assertEqual(graph["endpoints"][0]["evidence"]["line"], 6)

    def test_html_embeds_graph_and_is_deterministic(self):
        graph = builder.extract(FIXTURE)

        first = builder.render(graph)
        second = builder.render(builder.extract(FIXTURE))
        self.assertEqual(first, second)
        self.assertIn('id="graph-data" type="application/json"', first)
        embedded = first.split('<script id="graph-data" type="application/json">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(embedded), graph)


if __name__ == "__main__":
    unittest.main()
