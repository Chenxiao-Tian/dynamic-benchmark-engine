# R3.2 可恢复的本地动态触发扫描

[扫描器](../dbe/shadow_clock.py) 在两次轮询之间逐个重建与任务有关的时刻。每次只运行第一轮选卷，调用 [exam.freeze](../dbe/exam.py) 后记录可解释的动作、原因和试卷摘要。它不接入候选 Context、交付许可、消息队列或网络。所有时点的 `dispatch_allowed` 都固定为 `false`。

## 复现两分钟变更

安装仓库锁定依赖后，在项目根目录执行以下命令。

```bash
python -m probes.r32_clock
python -m pytest -q checks/test_r32_clock.py
```

[示例](../probes/r32_clock.py) 用独立临时数据库模拟会议地点在 09:22 到 09:24 短暂变化。09:21 关闭实例，09:35 重开。第一次恢复能重建两个边界。接着补入一条上游漏交、实际从 09:32 已可见的撤权记录，仍用 09:35 扫描，保留第一代并创建第二代。下表是第二代时间线。所有时间均为合成的东八区时间。

| 时刻 | 此时能看到什么 | 决策 | 审计修订号 |
|---|---|---|---|
| 09:00 | 已确认会议地点、开始时间、议题，会议材料可选 | start，生成首卷 | 1 |
| 09:20 | 收到一条未来生效的临时更正，当前值没变 | skip，提示下一时钟为 09:22 | 1 |
| 09:22 | 临时地点生效 | refresh，重算依据 | 2 |
| 09:24 | 临时地点失效，原地点恢复 | refresh，再次重算依据 | 3 |
| 09:32 | 会议地点授权撤销 | stop，停止评审 | 4 |
| 09:35 | 时间水位推进，再按同一输入重试 | 新增 0 条决定 | 4 |

只比较 09:21 与 09:35 的地点，会遗漏中间两次变化。这里两次 `refresh` 可以保持同一张卷的评分维度。查看 `rubric_fingerprint` 可以确认这一点。完整的 `fingerprint` 还绑定决策时刻、输入快照及评审结果，因此随重算改变。改为核对主持人、会议方式和议程时，评分维度本身也会变化。[回归测试](../checks/test_r32_clock.py) 单独验证了这个差别。

## 调用边界

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from secrets import token_bytes

from dbe.scenarios import _at
from dbe.shadow_clock import ShadowClock
from probes.r32_clock import timeline

task = timeline()
key = token_bytes(32)  # 仅用于这个临时目录的示例
with TemporaryDirectory() as directory:
    db = Path(directory) / "shadow.sqlite"
    first = ShadowClock(db, key).scan("demo", "meeting01", task, until=_at(21))
    assert first.next_boundary == _at(22)
    restarted = ShadowClock(db, key)
    second = restarted.scan("demo", "meeting01", task, until=_at(35))
    assert [d.action for d in second.decisions] == ["refresh", "refresh", "stop"]
    assert not second.dispatch_allowed
    history = restarted.history("demo", task.principal, "meeting01")
    assert len(history) == 5
```

- 调用方先按租户校验来源并隔离记录，传入初始 `login` 或 `task_start` 任务、完整的追加式观察记录和本次截止时刻。每次调用都要提供到该时刻的完整日志。若有后续意图变化，使用 `changes=[GoalChange(at=..., brief=...), ...]` 或传入已确认的 `requirements`。同一秒只允许一个不同的新目标。任务本体、选卷预算、提案和策略在同一条流内固定。
- [changes_due](../dbe/task_coordinator.py) 在上次水位之后、本次截止时刻及以前，收集可见事件和有效期边界。同秒只冻结一次，目标变更、到达、定时边界按此顺序确定信号名称，实际判定会考虑该秒全部已知输入。撤权优先。有效区间左闭右开，尚不可见的事件不能提前触发。仅已可见记录的未来边界能进入 `next_boundary`。该字段是唤醒提示，不能代替新事件到达时的调度。
- 每条流由租户、主体和任务号共同标识。每次扫描以 SQLite 单写事务串行地读取水位、写入脱敏决策、更新已见输入指纹与水位。水位表示已扫到的时刻，上一决策时刻用于比较状态，两者分开保存。即使中间没有决定，仍能推进水位。外层调度器只应在 `scan` 成功返回后确认输入。
- 同一流内使用 `(generation, at)` 识别决定。原样重复不新增记录。业务事件重投有新的到达时刻时仍会复审，若评审为 `skip` 则保持修订号。新补入的输入若早于或等于已提交水位，就在同一事务中从头重建新一代，保留旧记录。默认 `history` 只返回当前一代，`all_generations=True` 可核对旧决定。统计时不可将新旧两代相加。新一代的修订号从头计算，不能作为线上交付版本。
- 事件实际迟到时，保留真实的 `available_at`。例如 09:32 发生、09:35 才收到的撤权，应在 09:35 生效于观察者的判断。只有来源证明 09:32 已可见且先前漏交的记录，才适合示例中的历史补录。补录无法还原当时未被记录的数据。
- 受理范围内的旧记录被删除或覆盖、时间倒退、同任务配置改变、密钥变化、误用其他应用数据库都会被拒绝。失败后用同一文件与同一密钥重交完整日志。测试覆盖了冻结中途异常、子进程在两次写入之间强制退出、八次并发重复轮询、时区等价、同秒撤权和目标切换、五场景各五种变化。
- 数据库用独立 HMAC 指纹绑定流、输入、试卷和评分维度。明文仅保留时间、版本、决策码、状态、候选卷数量、不同合格卷数量及与第二张不同合格卷的分差等元数据。没有可比较的合格卷时分差为空。没有原始目标、主体现实名、证据内容、问题正文或答案值。时间与行为模式仍具敏感性，数据库需限制访问，使用独立私有目录。示例的公开密钥只用于合成回放。

## 仍需单独验证

这是单机、有限日志、由外部显式调用的扫描器。观察记录与后续意图分别最多 128 条，每次扫描占用一个 SQLite 写事务。没有常驻监听、跨机接管、自动清理、来源认证、跨租户存储授权或线上时延保证。Observation 不含租户字段，调用方必须提供可信的租户隔离。水位无法证明上游没有遗漏尚未交付的数据。运行规则或策略升级时应使用新的数据库或任务号并重新回放。本地稳定性结果不能推断真实来源覆盖率、选卷优于基线或消费者收益。
