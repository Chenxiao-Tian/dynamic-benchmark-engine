"""Scenario dispatch over shared orchestration, persistence, and reports.

Providers are registered by trusted Python code. No import path, evaluator, or
tool implementation is ever loaded from a candidate's input or output. The
original rescheduling APIs and their frozen instance bytes remain unchanged.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from importlib import import_module
from typing import Any


@dataclass(frozen=True)
class ScenarioSpec:
    id: str
    title: str
    domain: str
    modes: tuple[str, ...]
    generator_module: str
    context_module: str
    contract_module: str
    runtime_module: str
    grading_module: str
    controller_version: str

    def _module(self, role: str):
        return import_module(getattr(self, role + "_module"))

    def catalog(self) -> list[dict]:
        return self._module("generator").catalog()

    def recipes(self) -> list[dict]:
        return [r for r in self._module("generator").recipes() if r["scenario"] == self.id]

    def compile_recipe(self, recipe: dict, seed: int = 0) -> dict:
        if not isinstance(recipe, dict) or recipe.get("scenario") != self.id:
            raise ValueError("Recipe scenario does not match the selected provider")
        return self._module("generator").compile_recipe(recipe, seed)

    def validate_instance(self, instance: Any) -> list[str]:
        return self._module("generator").validate_instance(instance)

    def public_world(self, instance: dict, *, allow_legacy: bool = False) -> dict:
        return self._module("generator").public_world(instance, allow_legacy=allow_legacy)

    def is_blind_safe(self, instance: dict) -> bool:
        return self._module("generator").is_blind_safe(instance)

    def build_context(self, world: dict, mode: str = "reference") -> dict:
        if mode not in self.modes:
            raise ValueError(f"Mode {mode!r} is not supported by scenario {self.id!r}")
        return self._module("context").build_context(world, mode)

    def validate_context(self, context: Any) -> list[str]:
        return self._module("contract").validate_context_schema(context)

    def execute(self, world: dict, context: dict, environment: dict) -> dict:
        return self._module("runtime").execute(world, context, environment)

    def grade(self, instance: dict, context: dict, execution: dict) -> dict:
        return self._module("grading").grade(instance, context, execution)

    def evaluation_policy(self) -> dict:
        grader = self._module("grading")
        return {"evaluator_version": grader.EVALUATOR_VERSION,
                "score_profile": grader.SCORE_PROFILE,
                "controller": self.controller_version}

    def describe(self) -> dict:
        return {"id": self.id, "title": self.title, "domain": self.domain,
                "modes": list(self.modes),
                "generator_version": self._module("generator").GENERATOR_VERSION,
                "evaluation": self.evaluation_policy()}


_REGISTRY: dict[str, ScenarioSpec] = {}


def register_scenario(spec: ScenarioSpec) -> None:
    """Register trusted implementation code; duplicate IDs cannot be replaced."""
    if not isinstance(spec, ScenarioSpec):
        raise TypeError("Expected a ScenarioSpec")
    names = (spec.id, spec.title, spec.domain, spec.controller_version,
             spec.generator_module, spec.context_module, spec.contract_module,
             spec.runtime_module, spec.grading_module)
    if any(not isinstance(v, str) or not v.strip() for v in names):
        raise ValueError("Scenario metadata and module paths must be nonempty strings")
    if not isinstance(spec.modes, tuple) or not spec.modes or any(
        not isinstance(m, str) or not m for m in spec.modes
    ) or len(spec.modes) != len(set(spec.modes)) or "reference" not in spec.modes:
        raise ValueError("Scenario modes must be unique and include reference")
    if spec.id in _REGISTRY:
        raise ValueError(f"Scenario already registered: {spec.id}")
    _REGISTRY[spec.id] = spec


for _id, _title in (("dinner", "聚餐改期"), ("meeting", "会议改期")):
    register_scenario(ScenarioSpec(
        id=_id, title=_title, domain="rescheduling",
        modes=("reference", "native_calendar", "latest_message"),
        generator_module="totem_bench.generator", context_module="totem_bench.context",
        contract_module="totem_bench.context_contract", runtime_module="totem_bench.runtime",
        grading_module="totem_bench.grading", controller_version="fixed-controller-v1"))

register_scenario(ScenarioSpec(
    id="expense", title="报销材料整理与提交", domain="expense",
    modes=("reference", "stale_receipts", "duplicate_blind"),
    generator_module="totem_bench.domains.expense_fixtures",
    context_module="totem_bench.domains.expense_context",
    contract_module="totem_bench.domains.expense_context",
    runtime_module="totem_bench.domains.expense_runtime",
    grading_module="totem_bench.domains.expense_grading",
    controller_version="expense-fixed-v1"))


def get_scenario(scenario: str) -> ScenarioSpec:
    if not isinstance(scenario, str) or scenario not in _REGISTRY:
        raise ValueError(f"Unknown scenario: {scenario!r}")
    return _REGISTRY[scenario]


def scenario_for_instance(instance: dict) -> ScenarioSpec:
    if not isinstance(instance, dict) or not isinstance(instance.get("recipe"), dict):
        raise ValueError("Instance requires a recipe with an explicit scenario")
    return get_scenario(instance["recipe"].get("scenario"))


def select_scenarios(selector: str | None = None) -> list[ScenarioSpec]:
    if selector is None or selector == "all":
        return list(_REGISTRY.values())
    if selector in _REGISTRY:
        return [get_scenario(selector)]
    matches = [s for s in _REGISTRY.values() if s.domain == selector]
    if not matches:
        raise ValueError(f"Unknown scenario or domain: {selector!r}")
    return matches


def list_scenarios() -> list[dict]:
    return [s.describe() for s in _REGISTRY.values()]


def catalog(scenario: str | None = None) -> list[dict]:
    entries = {}
    for spec in select_scenarios(scenario):
        for component in spec.catalog():
            key = (component["id"], component["version"])
            if key in entries and entries[key] != component:
                raise ValueError(f"Conflicting registered component: {key}")
            entries[key] = deepcopy(component)
    return list(entries.values())


def recipes(scenario: str | None = None) -> list[dict]:
    result, seen = [], set()
    for spec in select_scenarios(scenario):
        for recipe in spec.recipes():
            key = (recipe["id"], recipe["version"])
            if key in seen:
                raise ValueError(f"Duplicate registered recipe: {key}")
            seen.add(key)
            result.append(deepcopy(recipe))
    return result


def compile_recipe(recipe: dict, seed: int = 0) -> dict:
    if not isinstance(recipe, dict):
        raise ValueError("Recipe must be an object")
    return get_scenario(recipe.get("scenario")).compile_recipe(recipe, seed)


def validate_instance(instance: Any) -> list[str]:
    try:
        spec = scenario_for_instance(instance)
    except ValueError as exc:
        return [str(exc)]
    return spec.validate_instance(instance)


def public_world(instance: dict, *, allow_legacy: bool = False) -> dict:
    return scenario_for_instance(instance).public_world(instance, allow_legacy=allow_legacy)


def is_blind_safe(instance: dict) -> bool:
    try:
        return scenario_for_instance(instance).is_blind_safe(instance)
    except (ValueError, KeyError, TypeError):
        return False


def evaluation_policy(instances: list[dict]) -> dict:
    """One campaign has one comparable evaluator/profile/controller tuple."""
    if not instances:
        raise ValueError("A campaign must contain at least one instance")
    policies = [scenario_for_instance(i).evaluation_policy() for i in instances]
    if any(p != policies[0] for p in policies[1:]):
        raise ValueError("Mixed scenario evaluation policies require separate campaigns; scores cannot be averaged")
    return policies[0]


def build_context(world: dict, mode: str = "reference") -> dict:
    """Public stdio-adapter convenience; old worlds use the rescheduling contract."""
    if not isinstance(world, dict):
        raise ValueError("Public world must be an object")
    return get_scenario(world.get("scenario", "dinner")).build_context(world, mode)
