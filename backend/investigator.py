"""Optional offline ADK agent. Plans read-only checks from a scoped claim snapshot."""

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
    """Compare recorded candidates without loading employee notes or receipt images."""
    state = tool_context.state
    rows = []
    for claim in state["linked"]:
        difference = "different currency"
        if claim["currency"] == state["currency"]:
            delta = Decimal(state["requested"] - claim["amount_minor"]) / 100
            difference = f"amount difference {state['currency']} {delta:,.2f}"
        rows.append(
            f"{claim['id']} - {claim['category']} on {claim['expense_date']} "
            f"({claim['status']}), {difference}"
        )
    return "\n".join(rows) or "No linked claims."


def policy_sources(tool_context: ToolContext) -> str:
    """Cite the policy effective on the expense date."""
    return (
        "\n".join(f"{x['citation']} - {x['text']}" for x in tool_context.state["rules"])
        or "No supporting clause found. Refer to Finance."
    )


def simulate_budget(tool_context: ToolContext) -> str:
    """Calculate remaining funds without making a reservation."""
    state = tool_context.state
    rest = Decimal(state["remaining_minor"] - state["extra_minor"]) / 100
    return f"After additional spending, {state['currency']} {rest:,.2f} remains."


def reconcile_amount(tool_context: ToolContext) -> str:
    """Compare amounts only when both currencies agree."""
    state = tool_context.state
    total = state["printed"]
    if total is None or state["printed_currency"] != state["currency"]:
        return "Receipt comparison unavailable. Verify the printed amount and currency."
    delta = Decimal(state["requested"] - total) / 100
    return f"Claim minus receipt {state['currency']} {delta:,.2f}."


def approval_requirements(tool_context: ToolContext) -> str:
    """Describe recorded blockers and reviewer-specific restrictions."""
    state = tool_context.state
    if state["status"] != "review":
        return f"Recorded status is {state['status']}."
    lines = list(state["reasons"])
    if state["exceptions"]:
        lines.append("Exception codes " + ", ".join(state["exceptions"]))
    if state["editors"]:
        lines.append("Material editors " + ", ".join(state["editors"]))
    return "\n".join(lines) or "Review the original evidence before recording a decision."


def budget_impact(tool_context: ToolContext) -> str:
    """Simulate this pending claim once, without double charging an existing hold."""
    state = tool_context.state
    current = state["remaining_minor"]
    if state["status"] != "review":
        return f"Current available funds {state['currency']} {Decimal(current) / 100:,.2f}."
    rest = Decimal(current - state["requested"]) / 100
    return f"If settled now, {state['currency']} {rest:,.2f} would remain."


class Investigator(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event]:
        state = ctx.session.state
        topic = state["topic"]
        if topic == "brief":
            tools = [reconcile_amount, explain_flags]
            if any(s.get("related") for s in state["signals"]):
                tools.append(find_related)
            if state["rules"] or state["retrieval"] == "no_policy":
                tools.append(policy_sources)
            tools.extend([budget_impact, approval_requirements])
        else:
            tools = [
                {
                    "flags": explain_flags,
                    "similar": find_related,
                    "policy": policy_sources,
                    "budget": simulate_budget,
                }[topic]
            ]
        for tool in tools:
            result = await FunctionTool(func=tool).run_async(args={}, tool_context=ToolContext(ctx))
            yield Event(
                author=self.name,
                content=types.Content(role="model", parts=[types.Part(text=str(result))]),
                custom_metadata={"tool": tool.__name__},
            )


async def investigate(topic: str, evidence: dict[str, Any]) -> tuple[str, list[str]]:
    app = "expense_intelligence"
    answers = []
    tools = []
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
                answers.append(event.content.parts[0].text)
                tools.append(str((event.custom_metadata or {})["tool"]))
    return "\n\n".join(answers), tools
