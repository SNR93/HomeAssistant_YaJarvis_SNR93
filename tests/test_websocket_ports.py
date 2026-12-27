import importlib.util
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "yajarvis_const", ROOT / "custom_components" / "yajarvis" / "const.py"
)
assert SPEC is not None and SPEC.loader is not None
CONSTANTS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CONSTANTS)


class WebSocketPortTests(unittest.TestCase):
    def test_standard_port_is_tried_before_advertised_fallback(self):
        self.assertEqual(
            CONSTANTS.websocket_port_candidates(45123),
            (9393, 45123),
        )

    def test_advertised_standard_port_is_not_tried_twice(self):
        self.assertEqual(CONSTANTS.websocket_port_candidates(9393), (9393,))

    def test_invalid_advertised_port_uses_standard_port_only(self):
        self.assertEqual(CONSTANTS.websocket_port_candidates(0), (9393,))


if __name__ == "__main__":
    unittest.main()
