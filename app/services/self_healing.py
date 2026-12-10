"""Self-healing test loop, installed as the orchestrator's handler for the `testing` node.

test → (failures?) → debug (fixes verified in isolation, committed only if regression passes)
→ re-test → … until all tests pass, no fix could be made in a round, or the configured
number of rounds is used up. The final report records bugs identified/resolved and any
unresolved failures; if failures remain, the node FAILS (it is never reported as passed),
which blocks deployment while independent agents continue.
"""
from __future__ import annotations

from app.agents.base_agent import AgentContext, AgentError
from app.agents.contracts import TestReport
from app.config.settings import get_settings
from app.orchestration.agent_registry import load_agent


class TestsStillFailing(AgentError):
    __test__ = False
    code = "tests_failing"


async def testing_with_self_healing(orch, ctx: AgentContext, testing_agent) -> TestReport:
    report: TestReport = await testing_agent.run(ctx)
    identified = {f.test for f in report.failures}
    rounds = 0
    max_rounds = get_settings().max_debug_retries
    debugger = load_agent("debugging")
    retest = type(testing_agent)(regenerate=False)
    while report.failures and rounds < max_rounds:
        rounds += 1
        await ctx.events.emit("debug.round", f"Self-healing round {rounds}/{max_rounds}: "
                              f"{len(report.failures)} failing test(s).", project_id=ctx.project_id, agent_id="debugging")
        debug = await debugger.run(ctx)
        if not debug.fixed:
            failing = {f.test for f in report.failures}
            if failing <= set(debug.unresolved):
                break  # every failure has used up its attempts; more rounds would change nothing
            continue  # rejected fixes, attempts remain: next round tries a different correction
        report = await retest.run(ctx)
        identified |= {f.test for f in report.failures}

    remaining = {f.test for f in report.failures}
    report.bugs_identified = len(identified)
    report.bugs_resolved = len(identified - remaining)
    report.debug_rounds = rounds
    report.unresolved = sorted(remaining)
    ctx.save_output("testing", report.model_dump(mode="json"))
    if remaining:
        await ctx.events.emit("tests.unresolved", f"{len(remaining)} test(s) still failing after {rounds} debugging "
                              "round(s); deployment is blocked until they pass.", level="error",
                              project_id=ctx.project_id, agent_id="testing", data={"unresolved": sorted(remaining)})
        raise TestsStillFailing(f"{len(remaining)} test(s) still failing after {rounds} debugging round(s): "
                                + ", ".join(sorted(remaining)[:5]), details={"unresolved": sorted(remaining)})
    if identified:
        await ctx.events.emit("tests.passed", f"Application successfully passed all tests after fixing "
                              f"{len(identified)} failure(s).", project_id=ctx.project_id, agent_id="testing")
    else:
        await ctx.events.emit("tests.passed", "Application successfully passed all tests.", project_id=ctx.project_id,
                              agent_id="testing")
    return report
