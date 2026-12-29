import re
import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import build_static_map as builder  # noqa: E402


class ExplorationPageTests(unittest.TestCase):
    def test_page_has_a_place_for_launch_files_and_code(self):
        page = builder.render(builder.extract(SKILL_ROOT / "fixtures" / "launch_ws"))
        self.assertIn("3 launch files, 8 node instances", page)
        self.assertIn("without a description", page)
        self.assertNotRegex(page, r"https?://")

    def test_exploration_does_not_change_the_drawing(self):
        graph = builder.extract(SKILL_ROOT / "fixtures" / "launch_ws")
        plain = {**graph, "launch_files": [], "instances": [], "symbols": []}
        drawings = [re.search(r"<svg.*?</svg>", builder.render(item), re.DOTALL).group() for item in (graph, plain)]
        self.assertEqual(*drawings)


if __name__ == "__main__":
    unittest.main()
