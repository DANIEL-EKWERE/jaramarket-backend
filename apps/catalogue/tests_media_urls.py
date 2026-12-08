"""Image URLs must never come back as bare storage keys.

The mobile apps decide how to load an image by looking at its prefix: a
string without "http" is treated as a BUNDLED ASSET (see the user app's
custom_image_view.dart). So a bare "advertisements/abc.jpg" does not fall
back to a broken-image icon -- it looks for a file inside the APK, fails,
and the slot renders empty. Nothing errors anywhere, which is why this went
unnoticed in production while every advertisement image was invisible.
"""
from django.test import SimpleTestCase, override_settings

from apps.catalogue.serializers import _full_image_url


class FullImageUrlTests(SimpleTestCase):
    BUCKET = "https://example-bucket.s3.us-east-1.amazonaws.com"

    @override_settings(MEDIA_BASE_URL=BUCKET)
    def test_relative_key_is_made_absolute(self):
        self.assertEqual(
            _full_image_url("advertisements/abc.jpg"),
            "https://example-bucket.s3.us-east-1.amazonaws.com/advertisements/abc.jpg")

    @override_settings(MEDIA_BASE_URL=BUCKET + "/")
    def test_trailing_slash_does_not_double_up(self):
        self.assertNotIn("//advertisements",
                         _full_image_url("advertisements/abc.jpg"))

    @override_settings(MEDIA_BASE_URL=BUCKET)
    def test_absolute_url_is_left_alone(self):
        """The local-disk upload branch already returns a full URL."""
        url = "https://api.jaramarket.com.ng/storage/advertisements/abc.jpg"
        self.assertEqual(_full_image_url(url), url)

    @override_settings(MEDIA_BASE_URL="")
    def test_empty_base_returns_an_unusable_bare_key(self):
        """Documents the production failure this guards against: with no
        base URL the app receives something it cannot load."""
        out = _full_image_url("advertisements/abc.jpg")
        self.assertFalse(out.startswith("http"),
                         "this is the bug -- the app cannot render it")

    def test_none_stays_none(self):
        self.assertIsNone(_full_image_url(None))


class MediaBaseUrlDerivationTests(SimpleTestCase):
    """python-decouple treats a present-but-empty env var as set, so
    `default=` alone does not protect the derivation."""

    def _derive(self, env_value, bucket="jara-bucket", region="eu-west-1"):
        # Mirrors the expression in jaraman/settings.py.
        s3_default = (f"https://{bucket}.s3.{region}.amazonaws.com"
                      if bucket else "")
        return (env_value or "").strip() or s3_default

    def test_unset_env_derives_from_the_bucket(self):
        self.assertEqual(self._derive(None),
                         "https://jara-bucket.s3.eu-west-1.amazonaws.com")

    def test_empty_env_still_derives_from_the_bucket(self):
        """The production case: MEDIA_BASE_URL defined but blank."""
        self.assertEqual(self._derive(""),
                         "https://jara-bucket.s3.eu-west-1.amazonaws.com")

    def test_whitespace_env_still_derives(self):
        self.assertEqual(self._derive("   "),
                         "https://jara-bucket.s3.eu-west-1.amazonaws.com")

    def test_explicit_env_wins(self):
        """A CloudFront or custom domain must still override."""
        self.assertEqual(self._derive("https://cdn.jaramarket.com.ng"),
                         "https://cdn.jaramarket.com.ng")

    def test_no_bucket_and_no_env_yields_empty(self):
        self.assertEqual(self._derive("", bucket=""), "")
