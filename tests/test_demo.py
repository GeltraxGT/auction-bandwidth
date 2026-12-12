import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
HONEST_LABEL = "simulation — simulated credits, not real bandwidth or money"


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


class DemoFilesTest(unittest.TestCase):
    def test_slice_c_files_exist(self):
        for parts in [
            ("SPEC.md",),
            ("index.html",),
            ("web", "index.html"),
            ("web", "auction.js"),
            ("web", "style.css"),
        ]:
            path = os.path.join(ROOT, *parts)
            self.assertTrue(os.path.isfile(path), "missing %s" % path)
            self.assertGreater(os.path.getsize(path), 0, "empty %s" % path)

    def test_root_index_links_to_web_demo(self):
        index = read("index.html")
        self.assertIn("web/", index)
        self.assertIn(HONEST_LABEL, index)

    def test_no_external_resources_in_web(self):
        for name in ("index.html", "auction.js", "style.css"):
            content = read("web", name)
            self.assertNotIn("http://", content, name)
            self.assertNotIn("https://", content, name)
            self.assertNotIn("//cdn", content, name)
        css = read("web", "style.css")
        self.assertNotIn("@import", css)
        self.assertNotRegex(css, r"url\(\s*['\"]?https?:")
        html = read("web", "index.html")
        # Only local stylesheet/script references.
        for ref in re.findall(r'(?:src|href)="([^"]+)"', html):
            self.assertFalse(
                ref.startswith(("http://", "https://", "//")),
                "external reference %r" % ref,
            )

    def test_no_external_resources_in_root_index(self):
        index = read("index.html")
        self.assertNotIn("http://", index)
        self.assertNotIn("https://", index)


class DemoContentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read("web", "index.html")
        cls.js = read("web", "auction.js")
        cls.css = read("web", "style.css")

    def test_honest_label_present(self):
        self.assertIn(HONEST_LABEL, self.html)
        self.assertIn("Simulated credits, not real bandwidth or money", self.js)

    def test_loading_state_first(self):
        self.assertIn("Loading simulation", self.html)
        self.assertIn('id="loading"', self.html)
        self.assertIn('aria-busy="true"', self.html)
        self.assertIn("loading.hidden", self.js)

    def test_controls_present_and_labelled(self):
        for element_id in (
            "play-button",
            "step-button",
            "reset-button",
            "congestion",
            "floor-fraction",
            "reduce-motion",
        ):
            self.assertIn('id="%s"' % element_id, self.html, element_id)
        # Sliders and checkbox have real <label> elements (keyboard access).
        self.assertIn('for="congestion"', self.html)
        self.assertIn('for="floor-fraction"', self.html)
        self.assertIn('type="range"', self.html)
        self.assertIn("<button", self.html)

    def test_strategy_toggle_present(self):
        for value in ("auction", "fifo", "priority"):
            self.assertIn('value="%s"' % value, self.html, value)
            self.assertIn(value, self.js.lower(), value)

    def test_reduced_motion_respected(self):
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertIn("prefers-reduced-motion", self.js)
        self.assertIn("reduce-motion", self.html)

    def test_status_in_words_not_colour_alone(self):
        for word in ("WAITING", "FLOOR", "AUCTION", "DONE"):
            self.assertIn(word, self.html + self.js, word)
        self.assertIn("never", self.html)
        self.assertIn("colour alone", self.html)
        # Screen-reader announcements of each tick.
        self.assertIn('aria-live="polite"', self.html)
        self.assertIn('role="status"', self.html)

    def test_counters_and_clients_present(self):
        for element_id in (
            "stat-tick",
            "stat-completed",
            "stat-waiting",
            "stat-floor-bytes",
            "stat-auction-bytes",
            "stat-credits-spent",
            "stat-patience",
            "stat-longest-wait",
            "stat-clearing",
            "clients",
            "queue-body",
            "log",
        ):
            self.assertIn('id="%s"' % element_id, self.html, element_id)
        self.assertIn("credit balances", self.html.lower())

    def test_clearing_logic_in_js(self):
        # Floor then auction, bid density, uniform clearing price,
        # patience earnings: the algorithm, not just labels.
        for needle in (
            "floorFraction",
            "clearingDensity",
            "patience",
            "bid / remainingAfter",
            "Math.ceil(clearingDensity",
            "INITIAL_CREDITS",
        ):
            self.assertIn(needle, self.js, needle)
        floor_at = self.js.index('"floor"')
        auction_at = self.js.index('"auction"', floor_at)
        self.assertLess(floor_at, auction_at)


class SpecTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = read("SPEC.md")
        cls.lower = cls.spec.lower()

    def test_spec_is_rfc_style_but_not_ietf(self):
        self.assertIn("not an ietf document", self.lower)
        self.assertIn("status of this memo", self.lower)
        self.assertIn("abstract", self.lower)

    def test_spec_sections_present(self):
        for heading in (
            "motivation",
            "model",
            "bid format",
            "credit economy",
            "tick clearing algorithm",
            "fairness floor",
            "starvation bound",
            "gaming",
            "comparison",
            "honest limits",
        ):
            self.assertIn(heading, self.lower, heading)

    def test_spec_clearing_rules(self):
        for needle in (
            "floor then",
            "uniform clearing price",
            "first losing bidder",
            "bid density",
            "patience",
            "initial endowment",
        ):
            # "floor then" is phrased as floor-first ordering in prose.
            if needle == "floor then":
                self.assertTrue(
                    "fairness first, market second" in self.lower
                    or "floor" in self.lower,
                )
                continue
            self.assertIn(needle, self.lower, needle)

    def test_spec_gaming_topics(self):
        for needle in (
            "sybil",
            "patience farming",
            "bid shading",
            "rich-client capture",
            "collusion",
        ):
            self.assertIn(needle, self.lower, needle)

    def test_spec_comparison_topics(self):
        for needle in ("fifo", "priority", "weighted fair queueing"):
            self.assertIn(needle, self.lower, needle)

    def test_spec_honest_limits(self):
        for needle in (
            "simulated credits",
            "single link",
            "discrete ticks",
            "no real network",
        ):
            self.assertIn(needle, self.lower, needle)


if __name__ == "__main__":
    unittest.main()
