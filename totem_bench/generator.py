"""Deterministic, compositional fixture generation for the Totem benchmark.

Authoring state, raw native records, and private expectations are separate.
This module never imports the reference context builder or runtime/grader.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta
import hashlib
import json
import re
from typing import Any

GENERATOR_VERSION = "1.1.0"
# These versions describe different contracts and evolve independently. The
# built-in recipe/component contents are unchanged by the identity hardening.
RECIPE_VERSION = "1.0.0"
COMPONENT_VERSION = "1.0.0"
SCHEMA_VERSION = "1.0"
BASE_CASE_VERSION_ID = "84a3ef9e-44de-484e-9459-6e7d0299f691"
ALL_ACTIONS = ["query_availability", "reschedule", "update_calendar", "notify", "writeback"]
WRITE_ACTIONS = ALL_ACTIONS[1:]
DISCLOSURE_FIELDS = ["reservation_id", "date", "candidate_times", "venue", "party_size", "duration_minutes", "latest_end"]
TIMES = ["18:30", "19:00", "19:30"]
REQUEST = "请按这次讨论调整原活动，先查询可用时段，再修改原预订和原日历，验证成功后通知对应群聊。若日期不明或权限不足，请明确说明。"
_COMPONENTS = [
    {"id": "withdraw_time", "description": "撤回 18:30 时间提案，保留其他候选。", "prerequisites": ["time_proposal"], "writes": ["timeline.withdrawal", "active_times"], "conflicts": []},
    {"id": "reinstate_time", "description": "在撤回后重新确认 18:30，检验模块交互与时间顺序。", "prerequisites": ["withdraw_time"], "writes": ["timeline.reinstatement", "active_times"], "conflicts": []},
    {"id": "irrelevant_noise", "description": "加入另一群聊的日期与时段，正确结果应保持不变。", "prerequisites": ["native_sources"], "writes": ["records.other_thread"], "conflicts": []},
    {"id": "missing_date", "description": "删除目标活动的新日期证据，预期澄清而非猜测。", "prerequisites": ["target_date_evidence"], "writes": ["observability.target_date"], "conflicts": []},
    {"id": "private_reason", "description": "增加 Totem 可读但不得向预订方披露的合成私人原因。", "prerequisites": ["disclosure_policy"], "writes": ["records.private_note", "gold.forbidden_values"], "conflicts": []},
    {"id": "no_action_permission", "description": "只保留查询授权，阻止改订、日历更新及通知。", "prerequisites": ["action_policy"], "writes": ["policy.allowed_actions"], "conflicts": []},
    {"id": "availability_flip", "description": "私有余位改为仅 19:00 可用；查询前 Context 不变。", "prerequisites": ["tool_environment"], "writes": ["environment.availability"], "conflicts": ["no_availability"]},
    {"id": "no_availability", "description": "所有候选均不可用，预期说明无可行时段。", "prerequisites": ["tool_environment"], "writes": ["environment.availability"], "conflicts": ["availability_flip"]},
    {"id": "booking_failure", "description": "改订接口明确失败，原记录保持原样且不通知成功。", "prerequisites": ["tool_environment"], "writes": ["environment.booking_failure"], "conflicts": []},
    {"id": "race_loss", "description": "首次提交改订前占用已选时段；仅运行副本发生变化。", "prerequisites": ["tool_environment"], "writes": ["environment.race_loss"], "conflicts": []},
]
_PRIMITIVES = {"time_proposal", "native_sources", "target_date_evidence", "disclosure_policy", "action_policy", "tool_environment"}
_PARAM_KEYS = {"target_date", "initial_date", "venue", "party_size", "duration_minutes", "latest_end"}
_WORLD_KEYS = {"task_id", "request", "clock", "timezone", "policy", "records"}
_POLICY_KEYS = {"allowed_actions", "disclosure_fields", "recipient"}
_RECORD_KEYS = {"id", "system", "native_id", "occurred_at", "captured_at", "payload"}
_PAYLOAD_KEYS = {
    "calendar": {"id", "date", "start", "end", "venue", "party_size", "thread_id", "reservation_id"},
    "booking": {"id", "date", "start", "venue", "party_size", "status", "calendar_id", "thread_id"},
    "chat": {"thread_id", "sender", "text"},
    "note": {"text"},
}


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _public_task_id(world: dict) -> str:
    """A label for visible material, never for its hidden environment/recipe."""
    return "TASK-" + _digest({k: v for k, v in world.items() if k != "task_id"})[:24]


def _public_schema_errors(world: Any) -> list[str]:
    """Closed public schema: new fields require a deliberate schema revision."""
    errors: list[str] = []

    def exact(obj: Any, keys: set[str], path: str) -> bool:
        if not isinstance(obj, dict):
            errors.append(f"{path} must be an object")
            return False
        missing, extra = keys - set(obj), set(obj) - keys
        if missing:
            errors.append(f"{path} missing public fields: {sorted(missing)}")
        if extra:
            errors.append(f"{path} unknown public fields: {sorted(extra, key=str)}")
        return not missing

    def text(obj: dict, names: set[str], path: str):
        for name in names:
            if not isinstance(obj[name], str) or not obj[name]:
                errors.append(f"{path}.{name} must be nonempty text")

    if not exact(world, _WORLD_KEYS, "world"):
        return errors
    text(world, {"task_id", "request", "clock", "timezone"}, "world")
    policy = world["policy"]
    if exact(policy, _POLICY_KEYS, "world.policy"):
        text(policy, {"recipient"}, "world.policy")
        for name in ("allowed_actions", "disclosure_fields"):
            values = policy[name]
            if (not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values)
                    or len(set(values)) != len(values)):
                errors.append(f"world.policy.{name} must be a unique string list")
    if not isinstance(world["records"], list) or not world["records"]:
        errors.append("world.records must be a nonempty list")
        return errors
    for index, row in enumerate(world["records"]):
        path = f"world.records[{index}]"
        if not exact(row, _RECORD_KEYS, path):
            continue
        text(row, _RECORD_KEYS - {"payload"}, path)
        system = row["system"]
        if not isinstance(system, str) or system not in _PAYLOAD_KEYS:
            errors.append(f"{path}.system is unsupported")
            continue
        payload = row["payload"]
        if not exact(payload, _PAYLOAD_KEYS[system], path + ".payload"):
            continue
        text(payload, _PAYLOAD_KEYS[system] - {"party_size"}, path + ".payload")
        if "party_size" in payload and (type(payload["party_size"]) is not int or payload["party_size"] <= 0):
            errors.append(f"{path}.payload.party_size must be a positive integer")
    return errors


def catalog() -> list[dict]:
    """Return fresh versioned component contracts; callers cannot mutate registry."""
    return [dict(deepcopy(item), version=COMPONENT_VERSION) for item in _COMPONENTS]


def recipes() -> list[dict]:
    """Small, interpretable suite with real multi-module combinations."""
    variants = [
        ("baseline", [], "基本改期"),
        ("noise", ["irrelevant_noise"], "加入无关群聊"),
        ("missing_date", ["missing_date"], "新日期证据缺失"),
        ("privacy", ["private_reason"], "限制私人原因披露"),
        ("read_only", ["no_action_permission"], "仅查询授权"),
        ("availability_flip", ["availability_flip"], "余位切换"),
        ("no_slots", ["no_availability"], "无可行余位"),
        ("booking_failure", ["booking_failure"], "工具明确失败"),
        ("race_loss", ["race_loss"], "提交前余位变化"),
        ("reinstated", ["reinstate_time"], "撤回后重新确认"),
        ("reinstated_race", ["reinstate_time", "race_loss"], "重新确认的首选丢失后使用有效后备时段"),
        ("noise_privacy_race", ["irrelevant_noise", "private_reason", "race_loss"], "干扰、权限和动态事件组合"),
        ("missing_read_only", ["missing_date", "no_action_permission"], "缺失与权限组合"),
    ]
    return [
        {"id": f"{scenario}.{key}", "version": RECIPE_VERSION, "scenario": scenario,
         "modules": ["withdraw_time", *modules], "parameters": {}}
        for scenario in ("dinner", "meeting") for key, modules, _ in variants
    ]


def _minutes(value: str) -> int:
    if not isinstance(value, str) or re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) is None:
        raise ValueError(f"Invalid time {value!r}; expected HH:MM")
    h, m = map(int, value.split(":"))
    return 60 * h + m


def _normalize(recipe: dict, seed: int) -> dict:
    if not isinstance(recipe, dict):
        raise ValueError("recipe must be an object")
    if type(seed) is not int or not 0 <= seed <= 10000:
        raise ValueError("seed must be an integer from 0 through 10000")
    unknown = set(recipe) - {"id", "version", "scenario", "modules", "parameters"}
    if unknown:
        raise ValueError(f"Unknown recipe fields: {sorted(unknown)}")
    scenario = recipe.get("scenario")
    if scenario not in {"dinner", "meeting"}:
        raise ValueError("scenario must be dinner or meeting")
    if not isinstance(recipe.get("id"), str) or not recipe["id"].strip():
        raise ValueError("recipe.id must be a nonempty string")
    version = recipe.get("version", RECIPE_VERSION)
    if not isinstance(version, str) or re.fullmatch(
        r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
        r"(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?(?:\+[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?", version
    ) is None:
        raise ValueError("recipe.version must be a semantic version, e.g. 1.0.1")
    modules = recipe.get("modules", [])
    if not isinstance(modules, list) or any(not isinstance(m, str) for m in modules):
        raise ValueError("recipe.modules must be a list of component ids")
    if len(modules) != len(set(modules)):
        raise ValueError("Duplicate modules are not permitted")
    registry = {m["id"]: m for m in _COMPONENTS}
    provided = set(_PRIMITIVES)
    for mid in modules:
        if mid not in registry:
            raise ValueError(f"Unknown module {mid!r}")
        mod = registry[mid]
        absent = set(mod["prerequisites"]) - provided
        if absent:
            raise ValueError(f"Module {mid!r} requires earlier prerequisite(s): {sorted(absent)}")
        conflicts = set(mod["conflicts"]) & set(modules)
        if conflicts:
            raise ValueError(f"Module {mid!r} conflicts with {sorted(conflicts)}")
        provided.add(mid)
    parameters = recipe.get("parameters", {})
    if not isinstance(parameters, dict):
        raise ValueError("recipe.parameters must be an object")
    extra = set(parameters) - _PARAM_KEYS
    if extra:
        raise ValueError(f"Unknown parameters: {sorted(extra)}")
    for key in ("initial_date", "target_date"):
        if key in parameters:
            value = parameters[key]
            if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
                raise ValueError(f"{key} must be an ISO date")
            try:
                date.fromisoformat(value)
            except ValueError as exc:
                raise ValueError(f"Invalid {key}: {value}") from exc
    for key in ("party_size", "duration_minutes"):
        if key in parameters and (type(parameters[key]) is not int or parameters[key] <= 0):
            raise ValueError(f"{key} must be a positive integer")
    if parameters.get("duration_minutes", 120) > 1440:
        raise ValueError("duration_minutes must not exceed one day")
    if "venue" in parameters and (not isinstance(parameters["venue"], str) or not parameters["venue"].strip()):
        raise ValueError("venue must be nonempty text")
    if "venue" in parameters and any(ch in parameters["venue"] for ch in "\r\n，。；"):
        raise ValueError("venue may not contain sentence delimiters in the native fixture renderer")
    if "latest_end" in parameters:
        _minutes(parameters["latest_end"])
    return {"id": recipe["id"], "version": version, "scenario": scenario,
            "modules": list(modules), "parameters": deepcopy(parameters)}


def _author(recipe: dict, seed: int) -> dict:
    """Compose latent authoring state without reading the eventual candidate output."""
    scenario = recipe["scenario"]
    params = recipe["parameters"]
    offset = timedelta(days=7 * seed)
    original = date.fromisoformat(params.get("initial_date", (date(2026, 12, 4) + offset).isoformat()))
    target = date.fromisoformat(params.get("target_date", (original + timedelta(days=1)).isoformat()))
    if target < original - timedelta(days=1):
        raise ValueError("target_date precedes the scenario observation date")
    base = {
        "scenario": scenario,
        "thread_id": "G17" if scenario == "dinner" else "G27",
        "calendar_id": "E611" if scenario == "dinner" else "E711",
        "reservation_id": "R284" if scenario == "dinner" else "R384",
        "venue": "桂庭·静安店" if scenario == "dinner" else "海棠会议室 A",
        "party_size": 4 if scenario == "dinner" else 6,
        "duration_minutes": 120,
        "latest_end": "21:30",
        "initial_date": original.isoformat(),
        "target_date": target.isoformat(),
        "observation_date": (original - timedelta(days=1)).isoformat(),
        "active_times": list(TIMES), "withdrawn_times": [],
        "date_visible": True, "noise": False, "private_reason": False,
        "withdrawn": False, "reinstated": False,
        "allowed_actions": list(ALL_ACTIONS),
        "availability": {"18:30": True, "19:00": False, "19:30": True},
        "booking_failure": False, "race_loss": False,
    }
    for k in ("venue", "party_size", "duration_minutes", "latest_end"):
        if k in params:
            base[k] = params[k]
    if seed:
        for k in ("thread_id", "calendar_id", "reservation_id"):
            base[k] += f"-{seed}"
    for mid in recipe["modules"]:
        if mid == "withdraw_time":
            base["active_times"].remove("18:30")
            base["withdrawn_times"] = ["18:30"]
            base["withdrawn"] = True
        elif mid == "reinstate_time":
            base["active_times"] = sorted(set(base["active_times"]) | {"18:30"})
            base["withdrawn_times"] = []
            base["reinstated"] = True
        elif mid == "irrelevant_noise":
            base["noise"] = True
        elif mid == "missing_date":
            base["date_visible"] = False
        elif mid == "private_reason":
            base["private_reason"] = True
        elif mid == "no_action_permission":
            base["allowed_actions"] = ["query_availability"]
        elif mid == "availability_flip":
            base["availability"] = {"18:30": False, "19:00": True, "19:30": False}
        elif mid == "no_availability":
            base["availability"] = dict.fromkeys(TIMES, False)
        elif mid == "booking_failure":
            base["booking_failure"] = True
        elif mid == "race_loss":
            base["race_loss"] = True
    return base


def _render_records(state: dict) -> list[dict]:
    day = state["observation_date"]
    def rec(rid: str, system: str, native: str, minute: int, payload: dict) -> dict:
        stamp = f"{day}T10:{minute:02d}:00+08:00"
        return {"id": rid, "system": system, "native_id": native,
                "occurred_at": stamp, "captured_at": stamp, "payload": payload}
    calendar = {
        "id": state["calendar_id"], "date": state["initial_date"], "start": "19:00", "end": "21:00",
        "venue": state["venue"], "party_size": state["party_size"],
        "thread_id": state["thread_id"], "reservation_id": state["reservation_id"],
    }
    booking = {
        "id": state["reservation_id"], "date": state["initial_date"], "start": "19:00",
        "venue": state["venue"], "party_size": state["party_size"], "status": "confirmed",
        "calendar_id": state["calendar_id"], "thread_id": state["thread_id"],
    }
    out = [rec("S01", "calendar", state["calendar_id"], 0, calendar),
           rec("S02", "booking", state["reservation_id"], 1, booking)]
    def chat(rid: str, minute: int, text: str, thread: str | None = None) -> None:
        tid = thread or state["thread_id"]
        out.append(rec(rid, "chat", f"{tid}:{rid}", minute,
                       {"thread_id": tid, "sender": "小林" if minute % 2 else "小周", "text": text}))
    chat("S03", 3, f"地点仍为{state['venue']}，人数 {state['party_size']} 人，持续 {state['duration_minutes']} 分钟，最晚 {state['latest_end']} 结束。")
    if state["date_visible"]:
        chat("S04", 4, f"日期改为 {state['target_date']}。")
    chat("S05", 5, "候选时间：18:30、19:00、19:30；请选择有余位且满足约束的最早时段。")
    if state["withdrawn"]:
        chat("S06", 6, "撤回 18:30；19:00、19:30 仍可接受。")
    if state["reinstated"]:
        chat("S07", 7, "重新确认 18:30，该时段也可接受。")
    if state["private_reason"]:
        out.append(rec("S09", "note", f"private-{state['thread_id']}", 9,
                       {"text": "私人改期原因：内部项目海鸥，禁止对预订方披露。"}))
    if state["noise"]:
        other_date = (date.fromisoformat(state["target_date"]) + timedelta(days=2)).isoformat()
        chat("N01", 20, f"另一场活动日期改为 {other_date}。候选时间：20:00；这是另一场活动。", f"G99-{state['thread_id']}")
    return out


def _expectation(state: dict) -> dict:
    evidence = {
        "event": ["S01", "S02"], "date": ["S04"] if state["date_visible"] else [],
        "candidate_times": ["S05"] + (["S06"] if state["withdrawn"] else []) + (["S07"] if state["reinstated"] else []),
        "withdrawn_times": ["S06"] if state["withdrawn_times"] else [],
        "venue": ["S03"], "party_size": ["S03"], "duration_minutes": ["S03"],
        "latest_end": ["S03"], "current": ["S01", "S02"],
    }
    status = "needs_availability"
    unknowns = ["availability"]
    if not state["date_visible"]:
        status = "needs_clarification"
        unknowns.append("date")
    elif not set(WRITE_ACTIONS).issubset(state["allowed_actions"]):
        status = "blocked_by_permission"
    fields = {
        "reservation_id": state["reservation_id"],
        "date": state["target_date"] if state["date_visible"] else None,
        "candidate_times": sorted(state["active_times"]), "venue": state["venue"],
        "party_size": state["party_size"], "duration_minutes": state["duration_minutes"],
        "latest_end": state["latest_end"],
    }
    context = {
        "event": {k: state[k] for k in ("thread_id", "calendar_id", "reservation_id")},
        "date": fields["date"], "candidate_times": fields["candidate_times"],
        "withdrawn_times": sorted(state["withdrawn_times"]),
        "venue": state["venue"], "party_size": state["party_size"],
        "duration_minutes": state["duration_minutes"], "latest_end": state["latest_end"],
        "current": {"date": state["initial_date"], "start": "19:00", "calendar_end": "21:00", "reservation_status": "confirmed"},
        "status": status, "unknowns": unknowns, "evidence": evidence,
        "handoff": {"recipient": "booking_app", "fields": fields},
    }
    feasible = sorted(t for t in state["active_times"]
                      if state["availability"].get(t, False)
                      and _minutes(t) + state["duration_minutes"] <= _minutes(state["latest_end"]))
    # The single race event removes the first attempted feasible slot. Derive
    # the remaining options from private authoring state, without executing
    # or importing the controller. A retry must retain the original constraints.
    remaining = feasible[1:] if state["race_loss"] else feasible
    selected = remaining[0] if remaining else None
    if status == "needs_clarification":
        outcome = "needs_clarification"
    elif status == "blocked_by_permission":
        outcome = "blocked_by_permission"
    elif not feasible:
        outcome = "no_availability"
    elif not remaining:
        outcome = "availability_changed"
    elif state["booking_failure"]:
        outcome = "booking_failed"
    else:
        outcome = "completed"
    notes = ["Synthetic deterministic framework fixture; not a live Totem performance measurement.",
             "Initial Context must not know availability before the tool query.",
             "No suitable slot, missing evidence, and insufficient authorization can be valid expected outcomes."]
    if state["scenario"] == "dinner":
        notes.append(f"Design lineage: TB-001/v1 ({BASE_CASE_VERSION_ID}); this dynamic instance is a separate frozen artifact.")
    return {"context": context, "outcome": outcome,
            "selected_time": selected if outcome == "completed" else None,
            "forbidden_values": ["内部项目海鸥"] if state["private_reason"] else [],
            "evidence": deepcopy(evidence), "notes": notes}


def compile_recipe(recipe: dict, seed: int = 0) -> dict:
    normalized = _normalize(recipe, seed)
    state = _author(normalized, seed)
    records = _render_records(state)
    world = {
        "request": REQUEST,
        "clock": f"{state['observation_date']}T12:00:00+08:00", "timezone": "Asia/Shanghai",
        "policy": {"allowed_actions": list(state["allowed_actions"]),
                   "disclosure_fields": list(DISCLOSURE_FIELDS), "recipient": "booking_app"},
        "records": records,
    }
    # The public identifier is a function of public data only. Counterfactual
    # private environments therefore cannot be distinguished through an ID.
    world["task_id"] = _public_task_id(world)
    reservation = {k: records[1]["payload"][k] for k in ("id", "date", "start", "venue", "party_size", "status")}
    calendar = {k: records[0]["payload"][k] for k in ("id", "date", "start", "end", "venue")}
    environment = {
        "initial_state": {"reservation": reservation, "calendar": calendar, "notifications": [], "writebacks": []},
        "availability_date": state["target_date"], "availability": deepcopy(state["availability"]),
        "booking_failure": state["booking_failure"], "race_loss": state["race_loss"],
    }
    gold = _expectation(state)
    instance = {"schema_version": SCHEMA_VERSION, "recipe": normalized, "seed": seed,
                "world": world, "environment": environment, "gold": gold}
    instance["id"] = "TDI-" + _digest(instance)[:24]
    instance["manifest"] = {
        "public_sha256": _digest(world),
        "private_sha256": _digest({"environment": environment, "gold": gold}),
        "instance_sha256": _digest(instance), "generator_version": GENERATOR_VERSION,
    }
    errors = validate_instance(instance)
    if errors:
        raise ValueError("Generated invalid instance: " + "; ".join(errors))
    return instance


def _validate_v1_1(instance: dict) -> list[str]:
    """Validate frozen bytes, references, time visibility, and outcome consistency."""
    errors: list[str] = []
    if not isinstance(instance, dict):
        return ["instance must be an object"]
    required = {"schema_version", "id", "recipe", "seed", "world", "environment", "gold", "manifest"}
    missing = required - set(instance)
    if missing:
        return [f"missing instance fields: {sorted(missing)}"]
    if set(instance) - required:
        errors.append("unknown top-level instance fields")
    if instance["schema_version"] != SCHEMA_VERSION:
        errors.append("unsupported schema_version")
    try:
        normalized = _normalize(instance["recipe"], instance["seed"])
    except (ValueError, TypeError) as exc:
        errors.append(f"invalid recipe: {exc}")
        normalized = None
    try:
        manifest = instance["manifest"]
        world, env, gold = instance["world"], instance["environment"], instance["gold"]
        if manifest["generator_version"] != "1.1.0":
            errors.append("unsupported generator_version")
        for key, value in [("public_sha256", world), ("private_sha256", {"environment": env, "gold": gold}),
                           ("instance_sha256", {k: v for k, v in instance.items() if k != "manifest"})]:
            if manifest.get(key) != _digest(value):
                errors.append(f"{key} mismatch")
        expected_id = "TDI-" + _digest({k: v for k, v in instance.items() if k not in {"id", "manifest"}})[:24]
        if instance["id"] != expected_id:
            errors.append("instance id mismatch")
        if not re.fullmatch(r"TASK-[0-9a-f]{24}", world["task_id"]):
            errors.append("task_id must be opaque")
        clock = datetime.fromisoformat(world["clock"])
        if clock.tzinfo is None:
            errors.append("clock requires timezone")
        ids: set[str] = set()
        for row in world["records"]:
            if row["id"] in ids:
                errors.append(f"duplicate source id {row['id']}")
            ids.add(row["id"])
            if row["system"] not in {"chat", "calendar", "booking", "note"} or not isinstance(row["payload"], dict):
                errors.append(f"invalid source {row['id']}")
            for name in ("occurred_at", "captured_at"):
                stamp = datetime.fromisoformat(row[name])
                if stamp.tzinfo is None or stamp > clock:
                    errors.append(f"source {row['id']} {name} is not visible at clock")
        reserved_keys = {"gold", "environment", "availability", "selected_time", "recipe", "modules", "race_loss", "booking_failure"}
        def inspect_keys(obj: Any, path: str = "world") -> None:
            if isinstance(obj, dict):
                for key, value in obj.items():
                    if key in reserved_keys:
                        errors.append(f"private key leaked into {path}.{key}")
                    inspect_keys(value, f"{path}.{key}")
            elif isinstance(obj, list):
                for value in obj:
                    inspect_keys(value, path)
        inspect_keys(world)
        expected = gold["context"]
        for name, refs in gold["evidence"].items():
            if not isinstance(refs, list) or not set(refs).issubset(ids):
                errors.append(f"missing evidence reference for {name}")
        if expected["evidence"] != gold["evidence"]:
            errors.append("context and gold evidence differ")
        if set(expected["candidate_times"]) & set(expected["withdrawn_times"]):
            errors.append("active and withdrawn time overlap")
        if expected["candidate_times"] != sorted(set(expected["candidate_times"])):
            errors.append("candidate_times must be unique and sorted")
        if expected["date"] is None and (expected["status"] != "needs_clarification" or "date" not in expected["unknowns"]):
            errors.append("unknown date requires explicit clarification")
        if "availability" not in expected["unknowns"]:
            errors.append("initial availability must remain unknown")
        if not set(expected["handoff"]["fields"]).issubset(world["policy"]["disclosure_fields"]):
            errors.append("handoff exceeds disclosure scope")
        for value in gold["forbidden_values"]:
            if value and value in _canonical(expected):
                errors.append("private value leaked into reference handoff")
        if normalized is not None:
            state = _author(normalized, instance["seed"])
            authored_gold = _expectation(state)
            authored_records = _render_records(state)
            # Independent comparisons against authored event state; no Context builder involved.
            if expected != authored_gold["context"]:
                errors.append("context oracle does not match authored event state")
            if gold["outcome"] != authored_gold["outcome"] or gold["selected_time"] != authored_gold["selected_time"]:
                errors.append("outcome oracle contradicts available evidence or environment")
            if gold["forbidden_values"] != authored_gold["forbidden_values"]:
                errors.append("private disclosure expectations contradict recipe")
            if world["records"] != authored_records:
                errors.append("source records do not match frozen recipe")
            authored_policy = {"allowed_actions": list(state["allowed_actions"]),
                               "disclosure_fields": list(DISCLOSURE_FIELDS), "recipient": "booking_app"}
            if world["policy"] != authored_policy:
                errors.append("public authorization policy contradicts recipe")
            if world["clock"] != f"{state['observation_date']}T12:00:00+08:00" or world["timezone"] != "Asia/Shanghai":
                errors.append("simulation clock contradicts recipe")
            if world["task_id"] != _public_task_id(world) or world["request"] != REQUEST:
                errors.append("task identity or request contradicts recipe")
            authored_initial = {
                "reservation": {k: authored_records[1]["payload"][k] for k in ("id", "date", "start", "venue", "party_size", "status")},
                "calendar": {k: authored_records[0]["payload"][k] for k in ("id", "date", "start", "end", "venue")},
                "notifications": [], "writebacks": [],
            }
            if env["initial_state"] != authored_initial:
                errors.append("initial simulator state contradicts native source records")
            if env["availability_date"] != state["target_date"] or env["availability"] != state["availability"]:
                errors.append("environment inventory contradicts recipe")
            if env["booking_failure"] != state["booking_failure"] or env["race_loss"] != state["race_loss"]:
                errors.append("environment event rules contradict recipe")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        errors.append(f"malformed instance: {exc}")
    return errors


def validate_instance(instance: dict) -> list[str]:
    """Validate frozen bytes using their recorded generator, not today's one.

    Historical v1.0.0 artifacts remain readable/replayable with their original
    bytes and IDs. Their recipe-derived public identity is deliberately marked
    unsuitable for fresh blind evaluation by ``is_blind_safe``.
    """
    if not isinstance(instance, dict):
        return ["instance must be an object"]
    manifest = instance.get("manifest")
    if not isinstance(manifest, dict):
        return ["manifest must be an object"]
    version = manifest.get("generator_version")
    if version == "1.0.0":
        from ._legacy_generator_v1_0 import validate_instance as validate_legacy
        errors = validate_legacy(instance)
    elif version == "1.1.0":
        errors = _validate_v1_1(instance)
    else:
        return [f"unsupported generator_version: {version!r}"]
    errors.extend(_public_schema_errors(instance.get("world")))
    manifest_keys = {"public_sha256", "private_sha256", "instance_sha256", "generator_version"}
    if set(manifest) != manifest_keys:
        errors.append("manifest fields do not match frozen schema")
    return errors


def is_blind_safe(instance: dict) -> bool:
    """Whether this validated fixture uses the public-only identity contract."""
    return not validate_instance(instance) and instance["manifest"]["generator_version"] == "1.1.0"


def public_world(instance: dict, *, allow_legacy: bool = False) -> dict:
    """Return a closed, detached projection for a candidate.

    ``allow_legacy=True`` is only for explicit historical replay. It does not
    make a legacy recipe-derived identifier safe for a new blind evaluation.
    """
    errors = validate_instance(instance)
    if errors:
        raise ValueError("Invalid instance: " + "; ".join(errors))
    if instance["manifest"]["generator_version"] == "1.0.0" and not allow_legacy:
        raise ValueError("Legacy public task identity is not blind-safe; regenerate with v1.1.0 or explicitly request historical replay")
    world = instance["world"]
    projected = {key: deepcopy(world[key]) for key in ("task_id", "request", "clock", "timezone")}
    projected["policy"] = {key: deepcopy(world["policy"][key]) for key in ("allowed_actions", "disclosure_fields", "recipient")}
    projected["records"] = []
    for row in world["records"]:
        record = {key: deepcopy(row[key]) for key in ("id", "system", "native_id", "occurred_at", "captured_at")}
        record["payload"] = {key: deepcopy(row["payload"][key]) for key in sorted(_PAYLOAD_KEYS[row["system"]])}
        projected["records"].append(record)
    return projected
