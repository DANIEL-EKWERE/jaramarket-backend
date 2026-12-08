"""Live Riders map rendering.

The map is the only screen where a silent failure is invisible: OpenStreetMap
answers a blocked client with HTTP 403 *and a valid PNG* that says "Access
blocked", so the browser renders it, Leaflet reports no error, and dispatch
sits looking at grey squares believing it is looking at a map. These tests
pin the two things that stop that: a configured fallback source, and the
status-code probe that triggers it.
"""
import io
import re
import shutil
import subprocess
import tempfile

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase


def _render():
    return render_to_string("webadmin/orders/logistics_map.html", {
        "tile_url": settings.MAP_TILE_URL,
        "tile_attribution": settings.MAP_TILE_ATTRIBUTION,
        "tile_fallback_url": settings.MAP_TILE_FALLBACK_URL,
        "tile_fallback_attribution": settings.MAP_TILE_FALLBACK_ATTRIBUTION,
        "tile_max_zoom": settings.MAP_TILE_MAX_ZOOM,
    })


class LogisticsMapTemplateTests(SimpleTestCase):
    def test_both_tile_sources_reach_the_page(self):
        html = _render()
        self.assertIn(settings.MAP_TILE_URL, html)
        self.assertIn(settings.MAP_TILE_FALLBACK_URL, html)

    def test_fallback_is_a_different_operator_from_the_primary(self):
        """A fallback on the same host would be blocked by the same ban."""
        def host(url):
            return url.split("/")[2].split(".")[-2]
        self.assertNotEqual(host(settings.MAP_TILE_URL),
                            host(settings.MAP_TILE_FALLBACK_URL))

    def test_page_probes_the_status_code_rather_than_trusting_tileerror(self):
        html = _render()
        self.assertIn("fetch(probeUrl(TILE.url)", html)
        self.assertIn("useFallback", html)

    def test_probe_substitutes_every_placeholder(self):
        """A leftover {z}/{x}/{y}/{r}/{s} would make the probe 404 and
        swap to the fallback on every single page load."""
        html = _render()
        start = html.index("function probeUrl")
        # Fixed window rather than brace-matching: the body is full of
        # brace literals ('{z}' and friends), so scanning for a closing
        # brace lands inside one of them.
        body = html[start:start + 400]
        for token in ("{z}", "{x}", "{y}", "{r}", "{s}"):
            self.assertIn("'%s'" % token, body,
                          "probeUrl does not replace %s" % token)

    def test_no_unrendered_template_comment_leaks_into_the_page(self):
        """Django only closes {# #} on a single line; a multi-line one is
        printed to the user verbatim."""
        html = _render()
        self.assertNotIn("{#", html)
        self.assertNotIn("{% comment", html)

    def test_attribution_is_present_for_whichever_source_is_used(self):
        """Both OSM and Esri require visible credit."""
        html = _render()
        self.assertIn("OpenStreetMap", html)
        self.assertIn("Esri", html)


def _map_script(html):
    """The inline <script> holding the map logic (the Leaflet CDN tag has a
    src attribute, so the bare-<script> pattern skips it)."""
    return re.findall(r"<script>(.*?)</script>", html, re.S)[-1]


def _assert_parses(testcase, js, label):
    node = shutil.which("node")
    if not node:
        testcase.skipTest("node not available to syntax-check")
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
        fh.write(js)
        path = fh.name
    result = subprocess.run([node, "--check", path],
                            capture_output=True, text=True)
    testcase.assertEqual(result.returncode, 0,
                         "%s produced invalid JavaScript:\n%s"
                         % (label, result.stderr))


class LogisticsMapScriptTests(SimpleTestCase):
    """The map script must survive a partial deploy.

    A template that lands without its view renders every tile_* variable as
    an empty string. Interpolated bare into a numeric position that gives
    `maxZoom: ,` -- a SyntaxError, which takes out the ENTIRE script: rider
    pins and the 10s poll die along with the tiles, so the page looks
    completely dead rather than merely unstyled.
    """

    def test_script_parses_with_the_full_context(self):
        _assert_parses(self, _map_script(_render()), "full context")

    def test_script_parses_with_no_context_at_all(self):
        """The regression: template deployed, view not."""
        html = render_to_string("webadmin/orders/logistics_map.html", {})
        _assert_parses(self, _map_script(html), "empty context")

    def test_no_bare_interpolation_is_left_in_the_template(self):
        """Any {{ }} outside quotes can emit '' into a syntax position."""
        raw = io.open(
            "apps/webadmin/templates/webadmin/orders/logistics_map.html",
            encoding="utf-8").read()
        # Skip // comments -- the one above this very pattern documents the
        # bug by quoting it.
        code = "\n".join(line for line in raw.splitlines()
                         if not line.strip().startswith("//"))
        for bad in ("maxZoom: {{", ": {{ tile", "= {{ tile"):
            self.assertNotIn(bad, code,
                             "unquoted interpolation %r can break the JS" % bad)

    def test_falls_back_to_working_defaults_without_a_context(self):
        """Degrading to a blank map would be its own silent failure."""
        js = _map_script(render_to_string(
            "webadmin/orders/logistics_map.html", {}))
        self.assertIn("tile.openstreetmap.org", js)
        self.assertIn("server.arcgisonline.com", js)
        self.assertIn("|| 19", js)


class TileDefaultDriftTests(SimpleTestCase):
    """The template hardcodes the same two tile URLs as settings, because
    it has to work when deployed without the view. Two copies of a value
    drift, and the failure is silent -- the map would quietly serve from
    whichever source the template happened to remember."""

    def _template_source(self):
        return io.open(
            "apps/webadmin/templates/webadmin/orders/logistics_map.html",
            encoding="utf-8").read()

    def test_primary_default_matches_settings(self):
        # The template splits the long URL across two JS string literals.
        collapsed = self._template_source().replace("' +\n            '", "")
        self.assertIn(settings.MAP_TILE_URL, collapsed)

    def test_fallback_default_matches_settings(self):
        collapsed = self._template_source().replace("' +\n            '", "")
        self.assertIn(settings.MAP_TILE_FALLBACK_URL, collapsed)

    def test_probe_builds_a_real_tile_path_for_the_primary(self):
        """Esri orders coordinates {z}/{y}/{x}. The probe does blind string
        replacement, so this guards against a path that 404s on every load
        and swaps to the fallback for no reason."""
        url = settings.MAP_TILE_URL
        for token, value in (("{z}", "6"), ("{x}", "32"),
                             ("{y}", "31"), ("{r}", ""), ("{s}", "a")):
            url = url.replace(token, value)
        self.assertNotIn("{", url, "probe left a placeholder unsubstituted")
        self.assertTrue(url.startswith("https://"))
