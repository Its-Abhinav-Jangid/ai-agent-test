import unittest

import main


class FakeSession:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"content": [{"type": "text", "text": "ok"}]}


class ToolRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_tool_calls_to_registered_session(self):
        session = FakeSession()
        registry = main.MCPToolRegistry(
            declarations=[], sessions={"myscheme_search_schemes": session}
        )
        result = await registry.call_tool("myscheme_search_schemes", {"keyword": "x"})
        self.assertEqual(result["content"][0]["text"], "ok")
        self.assertEqual(
            session.calls, [("myscheme_search_schemes", {"keyword": "x"})]
        )

    async def test_unknown_tool_raises_lookup_error(self):
        registry = main.MCPToolRegistry(declarations=[], sessions={})
        with self.assertRaises(LookupError):
            await registry.call_tool("unknown_tool", {})


class SchemaWorkaroundTests(unittest.TestCase):
    def test_boolean_additional_properties_does_not_crash(self):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"keyword": {"type": "string"}},
        }
        self.assertEqual(
            main._safe_filter_to_supported_schema(schema),
            schema,
        )


class PromptLoadingTests(unittest.TestCase):
    def test_executor_includes_discovery_skill_body(self):
        self.assertIn("MyScheme", main.EXECUTOR_INSTRUCTION)
        self.assertIn("primary and authoritative", main.EXECUTOR_INSTRUCTION)
        self.assertNotIn("---\nname:", main.EXECUTOR_INSTRUCTION)

    def test_synthesizer_requires_json_schema_and_source_metadata(self):
        self.assertIn("JSON object", main.SYNTHESIZER_INSTRUCTION)
        self.assertIn("sources", main.SYNTHESIZER_INSTRUCTION)
        self.assertIn("retrieval timestamp", main.SYNTHESIZER_INSTRUCTION)

    def test_config_includes_myscheme_fields(self):
        self.assertIn("myscheme_api_key", main.Config.__dataclass_fields__)
        self.assertIn("myscheme_mcp_url", main.Config.__dataclass_fields__)


if __name__ == "__main__":
    unittest.main()
