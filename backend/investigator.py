"""Optional offline ADK agent. Only the selected evidence is passed to its tool."""

from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import Any

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.runners import InMemoryRunner
from google.adk.tools.function_tool import FunctionTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types


def explain_flags(tool_context: ToolContext) -> str:
    """Explain the recorded reasons for review."""
    return (
        "\n".join(f"{x['code']} - {x['reason']}" for x in tool_context.state["signals"])
        or "No findings."
    )


def find_related(tool_context: ToolContext) -> str:
    """List matches already identified by the financial controls."""
    return (
        "\n".join(
            f"{x['code']} - {', '.join(x['related'])}"
            for x in tool_context.state["signals"]
            if x["related"]
        )
        or "No linked claims."
    )


def policy_sources(tool_context: ToolContext) -> str:
    """Cite the policy effective on the expense date."""
    return (
        "\n".join(f"{x['citation']} - {x['text']}" for x in tool_context.state["rules"])
        or "No applicable policy."
    )


def simulate_budget(tool_context: ToolContext) -> str:
    """Calculate remaining funds without making a reservation."""
    state = tool_context.state
    rest = Decimal(state["remaining_minor"] - state["extra_minor"]) / 100
    return f"After additional spending, {state['currency']} {rest:,.2f} remains."


class Investigator(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event]:
        tool = {
            "flags": explain_flags,
            "similar": find_related,
            "policy": policy_sources,
            "budget": simulate_budget,
        }[ctx.session.state["topic"]]
        result = await FunctionTool(func=tool).run_async(args={}, tool_context=ToolContext(ctx))
        yield Event(
            author=self.name,
            content=types.Content(role="model", parts=[types.Part(text=str(result))]),
        )


async def investigate(topic: str, evidence: dict[str, Any]) -> str:
    app = "expense_intelligence"
    result = "No evidence available."
    async with InMemoryRunner(agent=Investigator(name="investigator"), app_name=app) as runner:
        session = await runner.session_service.create_session(
            app_name=app, user_id="reviewer", state={**evidence, "topic": topic}
        )
        async for event in runner.run_async(
            user_id=session.user_id,
            session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text=topic)]),
        ):
            if event.content and event.content.parts and event.content.parts[0].text:
                result = event.content.parts[0].text
    return result
