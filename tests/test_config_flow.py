import asyncio
import sys
import types
import unittest
from pathlib import Path


class ConfigFlowStub:
    def __init_subclass__(cls, domain=None, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.domain = domain

    async def async_set_unique_id(self, unique_id):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self):
        return None

    def async_show_form(self, *, step_id):
        return {"type": "form", "step_id": step_id}

    def async_create_entry(self, *, title, data):
        return {"type": "create_entry", "title": title, "data": data}


homeassistant = types.ModuleType("homeassistant")
config_entries = types.ModuleType("homeassistant.config_entries")
config_entries.ConfigFlow = ConfigFlowStub
config_entries.FlowResult = dict
homeassistant.config_entries = config_entries
sys.modules["homeassistant"] = homeassistant
sys.modules["homeassistant.config_entries"] = config_entries

integration = types.ModuleType("custom_components.yajarvis")
integration.__path__ = [str(Path(__file__).parents[1] / "custom_components" / "yajarvis")]
sys.modules.setdefault("custom_components.yajarvis", integration)

from custom_components.yajarvis.config_flow import YaJarvisConfigFlow


class ConfigFlowTests(unittest.TestCase):
    def test_user_step_shows_setup_form(self):
        flow = YaJarvisConfigFlow()

        result = asyncio.run(flow.async_step_user())

        self.assertEqual(result, {"type": "form", "step_id": "user"})
        self.assertEqual(flow.unique_id, "yajarvis")

    def test_user_step_creates_single_discovery_entry(self):
        flow = YaJarvisConfigFlow()

        async def submit_form():
            await flow.async_step_user()
            return await flow.async_step_user({})

        result = asyncio.run(submit_form())

        self.assertEqual(
            result,
            {"type": "create_entry", "title": "YaJarvis", "data": {}},
        )


if __name__ == "__main__":
    unittest.main()
