import unittest
from unittest.mock import patch
import tempfile
from pathlib import Path

import arcgis_instance


class DesiredProviderTests(unittest.TestCase):
    def test_shared_instance_values_are_mapped_explicitly(self):
        self.assertEqual(
            arcgis_instance.determine_desired_provider(
                {"Proposed Is Shared Instance": "Y"}, 1, 1
            ),
            "DMaps",
        )
        self.assertEqual(
            arcgis_instance.determine_desired_provider(
                {"Proposed Is Shared Instance": "N"}, 0, 0
            ),
            "ArcObjects11",
        )

    def test_invalid_shared_instance_value_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "must be Y, N, or N/A"):
            arcgis_instance.determine_desired_provider(
                {"Proposed Is Shared Instance": "typo"}, 0, 0
            )

    def test_not_applicable_provider_is_preserved(self):
        self.assertIsNone(
            arcgis_instance.determine_desired_provider(
                {"Proposed Is Shared Instance": "N/A"}, 0, 0
            )
        )

        current_config = {
            "minInstancesPerNode": 1,
            "maxInstancesPerNode": 2,
            "provider": "DMaps",
        }
        with patch.object(arcgis_instance, "get_service_config", return_value=current_config), \
                patch.object(arcgis_instance, "edit_service_config") as edit_config, \
                patch.object(arcgis_instance, "update_provider") as update_provider:
            arcgis_instance.update_service("https://example.com/arcgis/admin", "Example.MapServer", "token", 3, 4, None)

        edit_config.assert_called_once()
        update_provider.assert_not_called()


class UpdateWorkflowTests(unittest.TestCase):
    def test_prod_update_requires_allow_prod(self):
        plan = [{"service_name": "Example.MapServer"}]
        with patch.object(arcgis_instance, "build_update_plan", return_value=plan):
            with self.assertRaisesRegex(ValueError, "requires --allow-prod"):
                arcgis_instance.update_environment("prod", "uat", yes=True)

    def test_update_plan_can_be_written_as_json(self):
        plan = [{"service_name": "Example.MapServer", "source_min": "1"}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.json"
            arcgis_instance.write_update_plan(str(path), plan)
            self.assertEqual(arcgis_instance.json.loads(path.read_text(encoding="utf-8")), plan)
