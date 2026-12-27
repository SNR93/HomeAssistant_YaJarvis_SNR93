import ast
import json
import re
import struct
import unittest
from pathlib import Path
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]


class ReleaseArtifactTests(unittest.TestCase):
    def test_release_tree_and_archives(self):
        releases = ROOT / "releases"
        self.assertEqual(
            {path.name for path in releases.iterdir() if path.is_dir()},
            {"HomeAssistant", "YaJarvis"},
        )
        current_versions = {
            "HomeAssistant": json.loads(
                (ROOT / "custom_components" / "yajarvis" / "manifest.json").read_text(encoding="utf-8")
            )["version"],
            "YaJarvis": json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["version"],
        }
        for component in ("HomeAssistant", "YaJarvis"):
            component_dir = releases / component
            version_dirs = [path for path in component_dir.iterdir() if path.is_dir()]
            self.assertTrue(version_dirs)
            self.assertTrue(all(re.fullmatch(r"\d+\.\d+\.\d+", path.name) for path in version_dirs))
            self.assertIn(current_versions[component], {path.name for path in version_dirs})
            for release_dir in version_dirs:
                version = release_dir.name
                archive_names = (
                    {"yajarvis-home-assistant.zip"}
                    if component == "HomeAssistant"
                    else {"jarvis-plugin-arm64.zip", "jarvis-plugin-armv7.zip"}
                )
                self.assertEqual({path.name for path in release_dir.iterdir()}, archive_names)
                for archive_name in archive_names:
                    with ZipFile(release_dir / archive_name) as archive:
                        self.assertIsNone(archive.testzip())
                        if component == "HomeAssistant":
                            self.assertIn("yajarvis/manifest.json", archive.namelist())
                            if version == current_versions[component]:
                                integration_manifest = json.loads(
                                    archive.read("yajarvis/manifest.json")
                                )
                                self.assertIn("zeroconf", integration_manifest["dependencies"])
                                connection = archive.read("yajarvis/connection.py").decode("utf-8")
                                self.assertIn("async_get_instance", connection)
                                self.assertNotIn("async_get_async_instance", connection)
                                module = ast.parse(connection)
                                callback = next(
                                    node
                                    for node in ast.walk(module)
                                    if isinstance(node, ast.FunctionDef)
                                    and node.name == "_service_changed"
                                )
                                self.assertEqual(
                                    [argument.arg for argument in callback.args.args],
                                    ["self", "zeroconf", "service_type", "name", "state_change"],
                                )
                                self.assertIn("yajarvis/brand/icon.png", archive.namelist())
                            continue
                        manifest = json.loads(archive.read("plugin.json"))
                        binary = archive.read("yajarvis-ha")
                        mode = (archive.getinfo("yajarvis-ha").external_attr >> 16) & 0o777
                        machine = struct.unpack("<H", binary[18:20])[0]
                        arch = {183: "arm64", 40: "armv7"}[machine]
                        self.assertEqual(archive_name, f"jarvis-plugin-{arch}.zip")
                        self.assertEqual(manifest["version"], version)
                        self.assertEqual(manifest["arch"], arch)
                        self.assertEqual(mode, 0o755)


if __name__ == "__main__":
    unittest.main()
