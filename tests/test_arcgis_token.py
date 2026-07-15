import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from arcgis_token import ArcGISTokenClient, configure, get_config_summary, load_env, normalize_base_url, save_env


class ConfigurationTests(unittest.TestCase):
    def test_base_url_generates_arcgis_endpoints(self):
        client = ArcGISTokenClient("user", "password", {"uat": "https://egis-uat.example.com"})
        self.assertEqual(client.get_admin_url("UAT"), "https://egis-uat.example.com/arcgis/admin")
        self.assertEqual(client.get_sharing_url("UAT"), "https://egis-uat.example.com/portal/sharing/rest")

    def test_base_url_requires_https_origin(self):
        with self.assertRaises(ValueError):
            normalize_base_url("http://example.com")
        with self.assertRaises(ValueError):
            normalize_base_url("https://example.com/arcgis")

    def test_env_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            save_env({"ARCGIS_USERNAME": "user", "ARCGIS_PASSWORD": "password"}, path)
            self.assertEqual(load_env(path)["ARCGIS_USERNAME"], "user")

    def test_config_summary_never_returns_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            save_env(
                {
                    "ARCGIS_USERNAME": "alice",
                    "ARCGIS_PASSWORD": "secret-value",
                    "ARCGIS_UAT_BASE_URL": "https://uat.example.com",
                },
                path,
            )
            summary = get_config_summary(path)

        self.assertTrue(summary["username_configured"])
        self.assertTrue(summary["password_configured"])
        self.assertEqual(summary["environments"]["UAT"], "https://uat.example.com")
        self.assertNotIn("alice", str(summary))
        self.assertNotIn("secret-value", str(summary))

    def test_config_allows_skipping_unconfigured_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            with patch("builtins.input", side_effect=["", ""]), patch("arcgis_token.getpass.getpass", return_value=""):
                summary = configure(("UAT",), path)

        self.assertEqual(summary["environments"]["UAT"], "not configured")
        self.assertFalse(summary["username_configured"])
        self.assertFalse(summary["password_configured"])
