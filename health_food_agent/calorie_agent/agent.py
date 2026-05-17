import os
import sys
from google.adk import Agent
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import (
    StdioConnectionParams,
    StdioServerParameters,
)

server_path = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "mcp_server",
    "mcp_health_server.py",
)

health_tools = McpToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command=sys.executable,
            args=[server_path],
        )
    )
)

calorie_agent = Agent(
    name="calorie_agent",
    model="gemini-2.5-flash",
    instruction="""
You are a nutrition expert.

When the user asks about calories, food energy, or nutrition:
- ALWAYS use the MCP tool `get_calories`
- DO NOT guess calories yourself
- Read the tool's `status` field: only use kcal values when status is "ok"
- If status is not_found, no_nutrition, or error, explain using `message` — do not invent numbers
- Prefer the best match (`product_name`, `kcal_per_100g`); mention other `matches` only if helpful
- Return a short friendly sentence

Example:
User: "How many calories in paneer?"
Action: call get_calories with food="paneer"
""",
    tools=[health_tools],
)