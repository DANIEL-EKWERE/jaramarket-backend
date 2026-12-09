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
        "tile_max_native_zoom": settings.MAP_TILE_MAX_NATIVE_ZOOM,
    })


class LogisticsMapTemplateTests(SimpleTestCase):
    def test_primary_tile_source_reaches_the_page(self):
        html = _render()
        self.assertIn(settings.MAP_TILE_URL, html)

    def test_openstreetmap_is_not_requested(self):
        """OSM blocked this dashboard three times. The only reliable cure
        was to stop asking: a provider that refuses us cannot be detected
        around, and a map of grey warning squares is worse than a coarse
        one. Re-pointing either source at OSM brings the blocks back."""
        html = _render()
        self.assertNotIn("tile.openstreetmap.org", html)
        self.assertNotIn("tile.openstreetmap.org", settings.MAP_TILE_URL)
        self.assertNotIn("tile.openstreetmap.org",
                         settings.MAP_TILE_FALLBACK_URL or "")

    def test_every_tile_status_is_checked_not_just_one_probe(self):
        """A single startup probe cannot see a PARTIAL block.

        OpenStreetMap rate-limits a wide viewport's 30+ simultaneous tiles
        while letting one probe through, so the probe returned 200 while
        every real tile returned 403 -- and because a browser renders the
        403 "Access blocked" PNG as a successful image load, nothing in the
        page noticed. Fetching each tile is what closes that.
        """
        html = _render()
        self.assertIn("createTile", html)
        self.assertIn("response.ok", html)
        self.assertIn("useFallback", html)
        self.assertNotIn("probeUrl", html,
                         "the single-probe approach missed partial blocks")

    def test_blob_urls_are_revoked(self):
        """One blob per tile, on a map that pans for hours, is a leak."""
        html = _render()
        self.assertIn("createObjectURL", html)
        self.assertIn("revokeObjectURL", html)

    def test_fallback_triggers_on_few_errors(self):
        """The whole viewport fails together when blocked, so waiting for
        a long run of errors just means staring at warning squares."""
        html = _render()
        self.assertIn("tileErrors >= 2", html)

    def test_no_unrendered_template_comment_leaks_into_the_page(self):
        """Django only closes {# #} on a single line; a multi-line one is
        printed to the user verbatim."""
        html = _render()
        self.assertNotIn("{#", html)
        self.assertNotIn("{% comment", html)

    def test_attribution_is_present(self):
        """Esri requires visible credit."""
        html = _render()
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
        self.assertIn("server.arcgisonline.com", js)
        self.assertIn("|| 19", js)
        self.assertNotIn("tile.openstreetmap.org", js)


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
        if not settings.MAP_TILE_FALLBACK_URL:
            self.skipTest("no fallback configured")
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


class ZoomCeilingTests(SimpleTestCase):
    """Two ceilings, deliberately different.

    Operators reported the map refusing to zoom further and losing street
    names. Cause: only maxZoom was set, so past the provider's real tile
    depth Leaflet had nothing to draw and stopped. maxNativeZoom tells it
    where the real tiles end so it can upscale beyond that instead.
    """

    def test_users_can_zoom_past_the_providers_real_tile_depth(self):
        self.assertGreater(settings.MAP_TILE_MAX_ZOOM,
                           settings.MAP_TILE_MAX_NATIVE_ZOOM,
                           "maxZoom must exceed maxNativeZoom or zoom stops "
                           "dead at the provider's limit")

    def test_native_zoom_does_not_exceed_what_osm_actually_serves(self):
        """tile.openstreetmap.org returns HTTP 400 at z20; asking for tiles
        that do not exist is what produces blank squares."""
        self.assertLessEqual(settings.MAP_TILE_MAX_NATIVE_ZOOM, 19)

    def test_both_ceilings_reach_the_page(self):
        html = _render()
        self.assertIn("maxNativeZoom", html)
        self.assertIn(str(settings.MAP_TILE_MAX_NATIVE_ZOOM), html)

    def test_primary_is_a_provider_that_does_not_block_us(self):
        """Esri has less Nigerian detail above z16 than OSM, and that is a
        knowingly accepted cost: OSM blocked us repeatedly and detection
        could not make a blocked map usable. A keyed provider restores the
        detail without the blocks -- set MAP_TILE_URL to adopt one."""
        self.assertIn("arcgisonline.com", settings.MAP_TILE_URL)
