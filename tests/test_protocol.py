import json
import sys
import types
import unittest
from pathlib import Path

integration = types.ModuleType("custom_components.yajarvis")
integration.__path__ = [str(Path(__file__).parents[1] / "custom_components" / "yajarvis")]
sys.modules.setdefault("custom_components.yajarvis", integration)
from custom_components.yajarvis.protocol import decode_frame, validate_text


class ProtocolTests(unittest.TestCase):
    def test_decodes_valid_request(self):
        frame = decode_frame(json.dumps({"v": 1, "id": "speaker:1", "type": "request", "method": "ha.search", "params": {}}))
        self.assertEqual(frame["method"], "ha.search")

    def test_rejects_wrong_protocol_and_bad_id(self):
        with self.assertRaises(ValueError):
            decode_frame('{"v":2,"id":"speaker:1","type":"request"}')
        with self.assertRaises(ValueError):
            decode_frame('{"v":1,"id":"","type":"request"}')

    def test_rejects_oversized_frame(self):
        with self.assertRaises(ValueError):
            decode_frame('{"v":1,"id":"speaker:1","type":"request","padding":"' + ("x" * 65536) + '"}')

    def test_text_limits_count_utf8_and_characters(self):
        self.assertEqual(validate_text("Привет"), "Привет")
        with self.assertRaises(ValueError):
            validate_text(" " * 2001)
        with self.assertRaises(ValueError):
            validate_text("я" * 2000 + "а")


if __name__ == "__main__":
    unittest.main()
