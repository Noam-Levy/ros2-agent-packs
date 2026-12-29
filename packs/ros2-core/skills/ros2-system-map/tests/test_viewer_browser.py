"""Use the generated page in a headless browser: search, selection, focus, keyboard and view."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from html import unescape
from pathlib import Path


SKILL_ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(SKILL_ROOT / "scripts"), str(Path(__file__).parent)]

import build_static_map as builder  # noqa: E402
from test_viewer_canvas import graph_of  # noqa: E402


BROWSER = next(filter(None, map(shutil.which, (
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))), None)

# Helpers for the driver scripts. `one` fails when the element does not exist.
DRIVER = """
const one = selector => { const e = document.querySelector(selector); if (!e) throw Error('no ' + selector); return e; };
const item = (kind, key) => one(`#canvas g[data-select="${kind}"][data-key="${key}"]`);
const press = (element, key) => element.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}));
const click = element => element.dispatchEvent(new MouseEvent('click', {bubbles: true}));
const type = text => { one('#search').value = text; one('#search').dispatchEvent(new Event('input', {bubbles: true})); };
const text = selector => one(selector).textContent.replace(/\\s+/g, ' ');
const on = () => [...document.querySelectorAll('#canvas [role=button].on')].map(e => e.dataset.key).sort();
const box = () => one('#canvas').getAttribute('viewBox').split(' ').map(Number);
const openView = id => { one('#view').value = id; one('#view').dispatchEvent(new Event('change', {bubbles: true})); };
const settle = () => new Promise(done => setTimeout(done, 500));
const inside = element => { const a = element.getBoundingClientRect(), b = one('#stage').getBoundingClientRect();
  return a.left >= b.left && a.right <= b.right && a.top >= b.top && a.bottom <= b.bottom; };
const pointer = (type, element, x, y, id = 1) => element.dispatchEvent(new PointerEvent(type,
  {pointerId: id, clientX: x, clientY: y, bubbles: true, cancelable: true, button: 0}));
"""


@unittest.skipUnless(BROWSER, "no Chrome or Chromium is installed")
class BrowserTests(unittest.TestCase):
    graph = graph_of(
        ["nav/Planner", "nav/Controller", "drive/Base", "drive/Helper"],
        [("topic", "/plan", "nav/Planner", "nav/Controller"), ("topic", "/cmd_vel", "nav/Controller", "drive/Base"),
         ("topic", "/plan", "drive/Helper", "nav/Controller"), ("service", "/reset", "nav/Planner", "drive/Base")],
        unresolved=["drive/Helper"],
        unattributed=[{"kind": "topic", "role": "publisher", "name": "/lost", "name_expression": '"/lost"',
                       "interface": None, "evidence": {"path": "src/plugin.cpp", "line": 3}}])

    def drive(self, script, graph=None, size="1280,800", flags=()):
        """Run a script in the page and return the object that it returns."""
        page = builder.render(graph or self.graph)
        run = (f"<script>{DRIVER}(async () => {{{script}}})().catch(e => ({{error: String(e)}})).then(value => {{"
               "const out = document.createElement('pre'); out.id = 'result'; out.textContent = JSON.stringify(value);"
               "document.body.append(out); });</script></body>")
        # A browser helper process can still write to the profile when the main process has stopped.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) \
                else tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "map.html"
            file.write_text(page.replace("</body>", run), encoding="utf-8")
            done = subprocess.run(
                [BROWSER, "--headless=new", f"--user-data-dir={directory}/profile", "--no-first-run", "--disable-gpu",
                 # Animation frames do not run with a virtual time budget.
                 # On macOS, Chrome runs from a temporary clone of itself, which can fail when several start together.
                 "--disable-features=MacAppCodeSignClone",
                 "--disable-background-networking", "--force-prefers-reduced-motion", f"--window-size={size}", "--virtual-time-budget=8000", *flags,
                 "--dump-dom", file.as_uri()], capture_output=True, text=True, timeout=60)
        found = re.search(r'<pre id="result">(.*?)</pre>', done.stdout, re.S)
        self.assertIsNotNone(found, done.stderr[-2000:])
        result = json.loads(unescape(found.group(1)))
        self.assertNotIn("error", result)
        return result

    def test_selecting_a_node_shows_its_details_and_neighbours(self):
        result = self.drive("""click(item('node', 'nav/Controller').querySelector('rect'));
            return {details: text('#details'), on: on(), href: one('#details a').getAttribute('href'),
                    pressed: item('node', 'nav/Controller').getAttribute('aria-pressed')};""")
        for part in ("Controller", "nav", "topic subscriber", "/plan", "topic publisher", "/cmd_vel", "Type", "src/file.cpp:7"):
            self.assertIn(part, result["details"])
        self.assertEqual(result["on"], ["drive/Base", "drive/Helper", "nav/Controller", "nav/Planner",
                                        "topic /cmd_vel", "topic /plan"])
        self.assertEqual(result["href"], "src/file.cpp#L7")
        self.assertEqual(result["pressed"], "true")

    def test_selecting_a_connection_shows_both_ends(self):
        result = self.drive("""click(item('channel', 'topic /plan'));
            const topic = text('#details');
            click([...document.querySelectorAll('#details [data-select=connection]')]
              .find(e => e.textContent.includes('Helper')));
            return {topic, connection: text('#details'), on: on()};""")
        self.assertIn("Publishers 2", result["topic"])
        self.assertIn("Subscribers 1", result["topic"])
        self.assertIn("Connections 2", result["topic"])
        self.assertIn("Topic connection", result["connection"])
        self.assertIn("topic publisher drive/Helper", result["connection"])
        self.assertIn("topic subscriber nav/Controller", result["connection"])
        self.assertEqual(result["on"], ["drive/Helper", "nav/Controller", "topic /plan"])

    def test_selecting_a_line_shows_its_connection(self):
        result = self.drive("""click(one('#canvas path[data-select=connection][data-key="3"]')); return {text: text('#details')};""")
        self.assertIn("Service connection/reset", result["text"])
        self.assertIn("service client nav/Planner", result["text"])
        self.assertIn("service server drive/Base", result["text"])

    def test_search_highlights_and_selects(self):
        result = self.drive("""type('PLAN');
            const found = {results: text('#results'), on: on()};
            press(one('#search'), 'ArrowDown');
            const first = document.activeElement.textContent;
            document.activeElement.click(); await settle();
            type('drive'); const packages = {results: text('#results'), on: on()};
            type('lost'); const lost = text('#results');
            click(one('#results button'));
            const details = text('#details');
            type('nothing here'); const none = {results: text('#results'), on: on()};
            type(''); return {found, first, packages, lost, details, none, closed: one('#results').hidden};""")
        self.assertIn("2 matches", result["found"]["results"])
        self.assertEqual(result["found"]["on"], ["drive/Helper", "nav/Controller", "nav/Planner", "topic /plan"])
        self.assertEqual(result["first"], "/plan")
        self.assertIn("Packages 1", result["packages"]["results"])
        self.assertEqual(result["packages"]["on"], ["drive/Base", "drive/Helper"])
        self.assertIn("/lost", result["lost"])
        self.assertIn("no known node", result["details"])
        self.assertIn("No connection found", result["details"])
        self.assertIn("0 matches", result["none"]["results"])
        self.assertEqual(result["none"]["on"], [])
        self.assertTrue(result["closed"])

    def test_keyboard_selects_and_escape_clears(self):
        result = self.drive("""const node = item('node', 'drive/Base'); node.focus();
            const focused = document.activeElement === node; press(node, 'Enter');
            const entered = text('#details h2'); press(node, 'Escape');
            const cleared = [text('#details h2'), on().length]; press(node, ' ');
            const spaced = text('#details h2'); press(node, 'd');
            const unreachable = [...document.querySelectorAll('#canvas [role=button]')].filter(e => e.tabIndex !== 0 || !e.getAttribute('aria-label'));
            return {focused, entered, cleared, spaced, active: document.activeElement.id, unreachable: unreachable.length};""")
        self.assertEqual(result, {"focused": True, "entered": "Base", "cleared": ["Overview", 0], "spaced": "Base",
                                  "active": "details", "unreachable": 0})

    def test_zoom_pan_and_fit(self):
        result = self.drive("""const start = box(); click(one('#zoom-in')); const zoomed = box();
            press(one('#canvas'), 'ArrowRight'); const panned = box();
            const c = one('#canvas');
            pointer('pointerdown', c, 400, 300); pointer('pointermove', c, 300, 250); pointer('pointerup', c, 300, 250);
            const dragged = box();
            c.dispatchEvent(new WheelEvent('wheel', {deltaY: 200, clientX: 400, clientY: 300, bubbles: true, cancelable: true}));
            const wheeled = box(); click(one('#fit')); await settle();
            return {start, zoomed, panned, dragged, wheeled, fitted: box()};""")
        self.assertLess(result["zoomed"][2], result["start"][2])
        self.assertGreater(result["panned"][0], result["zoomed"][0])
        self.assertGreater(result["dragged"][0], result["panned"][0])
        self.assertGreater(result["dragged"][1], result["panned"][1])
        self.assertGreater(result["wheeled"][2], result["dragged"][2])
        for before, after in zip(result["start"], result["fitted"]):
            self.assertAlmostEqual(before, after, places=3)

    def test_a_drag_does_not_select(self):
        result = self.drive("""const r = item('node', 'drive/Base').querySelector('rect');
            pointer('pointerdown', r, 400, 300); pointer('pointermove', r, 460, 330); pointer('pointerup', r, 460, 330); click(r);
            const after = text('#details h2'); click(r); return {after, then: text('#details h2')};""")
        self.assertEqual(result, {"after": "Overview", "then": "Base"})

    def test_focus_moves_the_view_to_the_selection(self):
        many = graph_of([f"p{i % 9}/Node{i:03}" for i in range(160)],
                        [("topic", "/one", "p0/Node000", "p1/Node001")])
        result = self.drive("""const node = item('node', 'p6/Node159'), pill = item('channel', 'topic /one');
            for (let i = 0; i < 6; i++) click(one('#zoom-in'));
            type('node159'); click(one('#results button')); await settle();
            const found = inside(node), away = inside(pill);
            pill.focus(); press(pill, 'Enter'); press(pill, 'f'); await settle();
            return {found, away, topic: inside(pill), scale: one('#stage').clientWidth / box()[2]};""", many)
        self.assertTrue(result["found"])
        self.assertFalse(result["away"])
        self.assertTrue(result["topic"])
        self.assertGreater(result["scale"], 0.6)

    def test_endpoints_without_a_node_stay_reachable(self):
        result = self.drive("""click(item('node', 'drive/Base'));
            click(one('nav [data-select=unattributed]')); return {text: text('#details')};""")
        self.assertIn("/lost", result["text"])
        self.assertIn("src/plugin.cpp:3", result["text"])

    def test_narrow_screen_has_no_horizontal_overflow(self):
        # A frame gives an exact width; the browser window itself has a minimum width.
        result = self.drive("""const frame = document.createElement('iframe'); frame.style.cssText = 'width:390px;height:780px;border:0';
            const copy = document.documentElement.outerHTML.replace(/<script>const one[^]*$/, '</body></html>');
            frame.srcdoc = copy; document.body.append(frame); await new Promise(done => frame.onload = done); await settle();
            const inner = frame.contentDocument, sizes = [...inner.querySelectorAll('.controls button')].map(b => b.offsetHeight);
            const canvas = inner.getElementById('stage').getBoundingClientRect(), panel = inner.querySelector('aside').getBoundingClientRect();
            return {width: inner.documentElement.scrollWidth, stage: canvas.height, panel: panel.height, below: panel.top >= canvas.bottom - 1,
                    bottom: panel.bottom, smallest: Math.min(...sizes)};""")
        self.assertEqual(result["width"], 390)
        self.assertGreater(result["stage"], 300)
        self.assertGreater(result["panel"], 200)
        self.assertTrue(result["below"])
        self.assertLessEqual(result["bottom"], 780)
        self.assertGreaterEqual(result["smallest"], 36)

    def test_focus_and_search_box_keep_the_selection(self):
        result = self.drive("""click(item('node', 'drive/Base')); const selected = on();
            type('helper'); click(one('#focus')); const focused = on();
            type('base'); click(one('#results button')); one('#search').blur(); one('#search').focus();
            return {selected, focused, again: on()};""")
        self.assertIn("topic /cmd_vel", result["selected"])
        self.assertEqual(result["focused"], result["selected"])
        self.assertEqual(result["again"], result["selected"])

    def test_search_finds_node_ids_and_unresolved_names(self):
        result = self.drive("""type('drive/help'); const id = text('#results'); type('topic_'); const source = text('#results');
            click(one('#results button')); return {id, source, details: text('#details h2')};""")
        self.assertIn("1 match", result["id"])
        self.assertIn("Unresolved names 1", result["source"])
        self.assertEqual(result["details"], "Helper")

    def test_connections_between_the_same_nodes_have_different_labels(self):
        graph = graph_of(["p/A", "p/B"], [("topic", "/x", "p/A", "p/B")])
        second = {**graph["endpoints"][0], "id": "second", "evidence": {"path": "src/file.cpp", "line": 30}}
        graph["endpoints"].append(second)
        graph["connections"].append({**graph["connections"][0], "id": "other", "source": "second"})
        result = self.drive("""click(item('channel', 'topic /x'));
            return {labels: [...document.querySelectorAll('#details [data-select=connection]')].map(e => e.textContent)};""", graph)
        self.assertEqual(len(set(result["labels"])), 2)

    def test_capital_shortcuts_work(self):
        result = self.drive("press(item('node', 'drive/Base'), 'D'); return {active: document.activeElement.id};")
        self.assertEqual(result["active"], "details")

    def test_small_landscape_screen(self):
        empty = self.drive("return {title: text('#details h2'), box: box()};", graph_of([]), size="740,360")
        self.assertLess(min(empty["box"][:2]), 0)
        result = self.drive("return {height: one('#stage').clientHeight, width: one('#stage').clientWidth};", size="740,460")
        self.assertGreater(result["height"], 180)
        self.assertGreater(result["width"], 300)

    def test_text_fits_in_its_box(self):
        long = "VeryLongImplementationNameForTheControllerOfTheRobotBase"
        graph = graph_of([f"a_package_with_a_long_name_for_this_check/{long}", "p/Short", f"q/{long}", "p/Other", "a_package_name_here/Node"],
                         [("topic", f"/robot/{long}/state", f"a_package_with_a_long_name_for_this_check/{long}", "p/Short"),
                          ("topic", "/n", "a_package_name_here/Node", "p/Other")],
                         unresolved=[f"a_package_with_a_long_name_for_this_check/{long}", f"q/{long}", "a_package_name_here/Node"])
        for each in (graph, self.graph):
            result = self.drive("""return {outside: [...document.querySelectorAll('#canvas g[role=button] text')].filter(text => {
                const a = text.getBBox(), b = text.closest('g').querySelector('rect').getBBox();
                return a.x < b.x || a.x + a.width > b.x + b.width; }).map(text => text.textContent)};""", each)
            self.assertEqual(result["outside"], [])

    def test_text_has_enough_contrast(self):
        script = """const canvas = document.createElement('canvas').getContext('2d');
            const rgb = color => { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = color; canvas.fillRect(0, 0, 1, 1); return [...canvas.getImageData(0, 0, 1, 1).data]; };
            const light = c => { const [r, g, b] = rgb(c).map(v => (v /= 255) <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4); return .2126 * r + .7152 * g + .0722 * b; };
            const ratio = (a, b) => { const [x, y] = [light(a), light(b)].sort((p, q) => q - p); return (x + .05) / (y + .05); };
            const style = (e, p) => getComputedStyle(e)[p]; click(item('node', 'drive/Helper'));
            const found = {};
            for (const text of document.querySelectorAll('#canvas g[role=button] text, #canvas g[role=button] tspan'))
              found[text.parentNode.getAttribute('class') + ' ' + text.getAttribute('class')] = ratio(style(text, 'fill'), style(text.closest('g').querySelector('rect'), 'fill'));
            for (const e of document.querySelectorAll('aside :is(p, dt, dd, a, button, .chip, .warn, code, h2, h3, small)')) {
              let back = e; while (rgb(style(back, 'backgroundColor'))[3] === 0) back = back.parentElement;
              found[e.tagName + ' ' + e.className] = ratio(style(e, 'color'), style(back, 'backgroundColor')); }
            // A line needs a ratio of 3, text needs 4.5.
            for (const e of document.querySelectorAll('#canvas .edge')) found['line ' + e.parentNode.getAttribute('class')] = 1.5 * ratio(style(e, 'stroke'), style(document.body, 'backgroundColor'));
            return {found, dark: matchMedia('(prefers-color-scheme: dark)').matches};"""
        for scheme, dark in ((1, False), (0, True)):
            result = self.drive(script, flags=[f"--blink-settings=preferredColorScheme={scheme}"])
            self.assertEqual(result["dark"], dark)
            self.assertGreater(len(result["found"]), 12)
            self.assertEqual({name: value for name, value in result["found"].items() if value < 4.5}, {})


if __name__ == "__main__":
    unittest.main()
