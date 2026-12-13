"""Operator-curated public navigation. No MCP caller can submit or activate a route."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .capabilities import Capability, resolve_task
from .connector import _blocked_url
from .journeys import RouteGoal, trace_route
from .layout_store import LayoutStore, SharedPath, _share_safe_url
from .volatility import volatility

_TASKS = {"release": "Find the latest version of ", "docs": "Open documentation for ",
          "product": "Open the product page for "}


@dataclass(frozen=True)
class Workflow:
    goals: tuple[RouteGoal, ...]
    via: frozenset[str]

    @property
    def policy(self) -> str:
        # Changing any approval creates a new namespace, never a wider grant.
        data = ["public-navigation-v1", self.goals[0].key, sorted(self.via),
                [goal.capability.target for goal in self.goals]]
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()

    def pages(self, goal: RouteGoal) -> frozenset[str]:
        if not goal.capability or goal.key != self.goals[0].key or not any(
                goal.capability.target == other.capability.target for other in self.goals):
            return frozenset()
        return self.via | {goal.start, goal.capability.target}


def parse_workflows(raw: str, urls: frozenset[str], approved: frozenset[str]) -> dict[str, Workflow]:
    specs = json.loads(raw)
    if not isinstance(specs, dict):
        raise ValueError("Expected named public workflow policies")
    policies = {}
    keys = set()
    for name, spec in specs.items():
        if (not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) or not isinstance(spec, dict)
                or set(spec) != {"start", "via", "subjects", "kind"}
                or not isinstance(spec["kind"], str) or spec["kind"] not in _TASKS
                or not isinstance(spec["start"], str)
                or not all(isinstance(spec[k], list) and all(isinstance(s, str) for s in spec[k])
                           for k in ("via", "subjects")) or not 2 <= len(spec["subjects"]) <= 100):
            raise ValueError("Invalid public workflow policy")
        start, via = spec["start"], frozenset(spec["via"])
        goals = []
        targets = set()
        for subject in spec["subjects"]:
            cap = resolve_task(_TASKS[spec["kind"]] + subject, start, urls)
            if (not isinstance(cap, Capability) or cap.kind != spec["kind"] or cap.subject != subject
                    or cap.target in targets or any(cap.is_sibling(url) for url in via | {start})):
                raise ValueError("Expected distinct public sibling destinations")
            targets.add(cap.target)
            goals.append(RouteGoal(start, subject, cap))
        pages = via | targets | {start}
        if (not pages <= approved or not pages <= urls or any(
                not _share_safe_url(url) or urlsplit(url)[:2] != urlsplit(start)[:2]
                or not re.fullmatch(r"/[a-zA-Z0-9_./-]*", urlsplit(url).path)
                or {"..", "."}.intersection(urlsplit(url).path.split("/"))
                or _blocked_url(url) or volatility(url) == "high" for url in pages)):
            raise ValueError("Public workflows require explicit, stable same-origin HTTPS navigation approvals")
        if len({goal.key for goal in goals}) != 1 or goals[0].key in keys:
            raise ValueError("Expected one unique destination template per workflow")
        keys.add(goals[0].key)
        policies[name] = Workflow(tuple(goals), via)
    return policies


def verify_and_publish(store: LayoutStore, workflow: Workflow, *, allow_local: bool = False) -> bool:
    """Reproduce the private candidate in two disposable contexts, without discovery or repair."""
    policy = workflow.policy
    previous = store.workflow_status(policy)
    key = workflow.goals[0].key
    marks = store.workflow_candidate(policy, key)
    if not marks or len(workflow.goals) < 2:
        return False
    for goal in workflow.goals[:2]:
        pages = workflow.pages(goal)
        if not pages:
            return False
        visit = trace_route(goal, marks, pages, allow_local=allow_local)
        if (not visit or not visit.text or visit.url != goal.capability.target or visit.extra
                or visit.mismatch or visit.changed is not None or visit.replaced):
            return False
    path = SharedPath(policy, previous["version"] + 1, marks)
    return store.publish_verified_path(path, key, previous)
