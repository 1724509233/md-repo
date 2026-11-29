"""OpenAI tool schema hygiene (2026-11-28): one dedented description per tool.

The args-model docstring is the tool description (lifted by
openai.pydantic_function_tool). It used to leak twice —
function.description AND parameters.description (token waste on every
request) — and keep class-body indentation on continuation lines.
"""
from server.agent.tools import TOOLS


def test_no_duplicate_description_in_parameters():
    for t in TOOLS:
        assert "description" not in t["function"]["parameters"], t["function"]["name"]


def test_description_dedented():
    for t in TOOLS:
        desc = t["function"].get("description", "")
        assert "\n  " not in desc and "\n\t" not in desc, t["function"]["name"]


def test_every_tool_has_real_description():
    """No args model falls back to the SDK's default placeholder string."""
    for t in TOOLS:
        desc = t["function"].get("description", "")
        assert desc and not desc.startswith("A pydantic BaseModel"), t["function"]["name"]


def test_field_descriptions_survive():
    """Hygiene must not strip per-field Field(description=...) entries."""
    delete = next(t for t in TOOLS if t["function"]["name"] == "delete_doc")
    assert delete["function"]["parameters"]["properties"]["path"]["description"]
