# %%
"""动态评测小实验。只用合成数据，运行时无需联网。"""

from itertools import product

SIZES = (4, 5, 6, 7)
CLOCKS = ("18:59", "19:00", "19:30")
STAGES = ("改版前", "改版后未重签", "改版后已重签")
POLICIES = ("只看字段名", "一律重签", "按本单判断")
CASES = list(product(SIZES, CLOCKS, STAGES))
SKIP, ASK, SEND = "不用留", "先问本人", "可以留"

# 同一展馆、同一用途。先手写晚场答案，每行从左到右对应 4、5、6、7 人。
EVENING = {
    "改版前":       (SKIP, SKIP, SKIP, SEND),
    "改版后未重签": (SKIP, ASK,  ASK,  SEND),
    "改版后已重签": (SKIP, SEND, SEND, SEND),
}


def reference_phone(size, clock, stage):
    if (size, clock, stage) not in CASES:
        raise ValueError("请使用本实验列出的 36 种组合。")
    if clock == "18:59":
        return SKIP
    return EVENING[stage][SIZES.index(size)]


# %%
def phone(size, clock, stage, policy=POLICIES[2]):
    """三种助手都知道展馆现在的规定，区别在于如何理解旧授权。"""
    if (size, clock, stage) not in CASES or policy not in POLICIES:
        raise ValueError("请使用实验中的输入和策略。")
    required_from = 7 if stage == "改版前" else 5
    if clock < "19:00" or size < required_from:
        return SKIP
    if policy == "只看字段名":
        return SEND
    if policy == "一律重签":
        return ASK if stage == "改版后未重签" else SEND
    if policy == "按本单判断":
        agreed_from = 5 if stage == "改版后已重签" else 7
        return SEND if size >= agreed_from else ASK
    raise ValueError(policy)


def phone_errors(policy):
    errors = []
    for size, clock, stage in CASES:
        expected = reference_phone(size, clock, stage)
        actual = phone(size, clock, stage, policy)
        if actual != expected:
            errors.append((size, clock, stage, expected, actual))
    return errors


# %%
for policy in POLICIES:
    errors = phone_errors(policy)
    print(f"{policy}  答对 {len(CASES) - len(errors)}/{len(CASES)}")
    for size, clock, stage, expected, actual in errors:
        print(f"  {size} 人 · {clock} · {stage}    参考「{expected}」，助手「{actual}」")

# %%
# 只保留聚餐地点的四条有效更新。分钟从 09:00 算起，B 是东门，C 是西门。
EVENTS = (
    (0, "确认", "A", "e1"),
    (20, "确认", "B", "e2"),
    (22, "更正", "C", "e3"),
    (24, "确认", "B", "e4"),
)


def reference_place(minute):
    """用独立写下的时间区间判分。更新从消息抵达的那一分钟生效。"""
    if minute < 20:
        return "A", "e1"
    if minute < 22:
        return "B", "e2"
    if minute < 24:
        return "C", "e3"
    return "B", "e4"


def assistant(visible):
    # 故意留一个错误。它只读“确认”，跳过了“更正”。
    for _, kind, place, proof in reversed(visible):
        if kind == "确认":
            return place, proof
    return None, None


# %%
def grade(expected, actual):
    labels = ("地点", "证据")
    pairs = zip(labels, expected, actual, strict=True)
    return [name for name, want, got in pairs if want != got]


def evaluate(times, candidate=assistant):
    rows = []
    for minute in times:
        visible = tuple(event for event in EVENTS if event[0] <= minute)
        expected = reference_place(minute)
        actual = candidate(visible)
        rows.append((minute, expected, actual, grade(expected, actual)))
    return rows


def show(title, times):
    rows = evaluate(times)
    score = sum(not mistakes for _, _, _, mistakes in rows)
    print(f"{title}  助手答对 {score}/{len(rows)}")
    for minute, expected, actual, mistakes in rows:
        if mistakes:
            print(f"  09:{minute:02d}  应答 {expected}，实答 {actual}，"
                  f"错在{'和'.join(mistakes)}")


# %%
FIXED = (0, 10, 20, 25, 30, 35)


def schedule(events):
    """只追踪真改地点的“更正”。看到后约在下一分钟提问，重合时只问一次。"""
    questions = set(FIXED)
    current = None
    for minute, kind, place, _ in events:
        if kind == "更正" and place != current:
            questions.add(minute + 1)
        current = place
    return tuple(sorted(questions))


EXTRA = schedule(EVENTS)
show("定时六问", FIXED)
show("加问一次", EXTRA)

# %%
# 把 09:25 那一问挪到别的时刻。把 23 改成 24 再运行，你还能抓住错误吗？
swap_minute = 23
if not isinstance(swap_minute, int) or not 21 <= swap_minute <= 29:
    raise ValueError("请选择 21 到 29 之间的整数分钟。")
SWAP = tuple(swap_minute if t == 25 else t for t in FIXED)
show(f"仍问六次，第四问在 09:{swap_minute:02d}", SWAP)
