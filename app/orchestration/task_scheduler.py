"""Pure scheduling logic (no I/O) so it can be tested exhaustively.

- a node is READY when it is pending and every dependency is completed, or failed/blocked
  but optional
- a pending node whose required dependency failed or is blocked becomes BLOCKED
- ready nodes are ordered by: length of the longest chain of work waiting on them
  (critical path first), then by priority, then by id
"""
from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from app.database.models import TaskStatus
from app.orchestration.workflow_manager import WorkflowNode

DONE = TaskStatus.COMPLETED
FAILED_LIKE = (TaskStatus.FAILED, TaskStatus.BLOCKED)


def _dependency_satisfied(dep: str, statuses: Mapping[str, TaskStatus], nodes: Mapping[str, WorkflowNode]) -> bool:
    st = statuses.get(dep)
    if st == DONE:
        return True
    return st in FAILED_LIKE and nodes[dep].optional


def nodes_to_block(nodes: Mapping[str, WorkflowNode], statuses: Mapping[str, TaskStatus]) -> dict[str, str]:
    """Pending nodes that can never run, with the reason."""
    out: dict[str, str] = {}
    changed = True
    current = dict(statuses)
    while changed:  # propagate transitively
        changed = False
        for nid, node in nodes.items():
            if current.get(nid) != TaskStatus.PENDING:
                continue
            bad = [d for d in node.depends_on if current.get(d) in FAILED_LIKE and not nodes[d].optional]
            if bad:
                out[nid] = f"Blocked because {', '.join(bad)} did not complete"
                current[nid] = TaskStatus.BLOCKED
                changed = True
    return out


def ready_nodes(nodes: Mapping[str, WorkflowNode], statuses: Mapping[str, TaskStatus]) -> list[str]:
    finished = (DONE, *FAILED_LIKE)
    ready = [nid for nid, node in nodes.items()
             if statuses.get(nid) == TaskStatus.PENDING
             and all(_dependency_satisfied(d, statuses, nodes) for d in node.depends_on)
             and all(statuses.get(w, DONE) in finished for w in node.waits_for)]
    depth = _downstream_depths(tuple(sorted((n.agent_id, n.depends_on + n.waits_for) for n in nodes.values())))
    return sorted(ready, key=lambda n: (-depth.get(n, 0), nodes[n].priority, n))


@lru_cache(maxsize=32)
def _downstream_depths(edges: tuple[tuple[str, tuple[str, ...]], ...]) -> dict[str, int]:
    children: dict[str, list[str]] = {n: [] for n, _ in edges}
    for n, deps in edges:
        for d in deps:
            children.setdefault(d, []).append(n)
    memo: dict[str, int] = {}

    def depth(n: str, seen: frozenset = frozenset()) -> int:
        if n in memo:
            return memo[n]
        if n in seen:
            return 0
        memo[n] = 1 + max((depth(c, seen | {n}) for c in children.get(n, [])), default=0)
        return memo[n]

    return {n: depth(n) for n in children}


def workflow_finished(statuses: Mapping[str, TaskStatus]) -> bool:
    return all(s in (DONE, *FAILED_LIKE) for s in statuses.values())


def progress(statuses: Mapping[str, TaskStatus]) -> float:
    if not statuses:
        return 0.0
    return round(100 * sum(s == DONE for s in statuses.values()) / len(statuses), 1)
