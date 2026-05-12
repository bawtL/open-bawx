"""Verify MCP server registers all expected tools."""
import sys
import os
import asyncio
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import mcp

EXPECTED_TOOLS = [
    "memory_search", "identity_recall", "memory_context",
    "session_start", "session_journal",
    "concept_timeline", "concept_map",
    "calibrate_confidence", "apply_confidence_calibration", "find_duplicates",
    "score_importance", "importance_overview",
    "detect_contradictions", "contradiction_overview",
    "classify_privacy", "privacy_overview",
    "update_relationship", "relationship_timeline",
]


def test_server_has_all_tools():
    tools = asyncio.run(mcp.list_tools())
    tool_names = [t.name for t in tools]
    for name in EXPECTED_TOOLS:
        assert name in tool_names, f"{name} not found in {tool_names}"


def test_server_tool_count():
    tools = asyncio.run(mcp.list_tools())
    assert len(tools) == len(EXPECTED_TOOLS), f"Expected {len(EXPECTED_TOOLS)} tools, got {len(tools)}"
