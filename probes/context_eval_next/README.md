# F · 独立合成回归

R3.1 内部评估工具，只运行至预览层。未调用外部服务、未触达业务接收人。预登记见 [REGISTER.md](REGISTER.md)。旧数据及新合成集都不能证明真实业务增益。共享机器上的私有目录、分步进程和指纹只能减少误读和发现漂移，不能证明人员隔离、外部时间戳或独立真实标注。

## 公开复算

在仓库根目录使用 Python 3.12 及已安装的项目依赖。命令只创建新文件，标准输出为新文件 SHA-256。源码漂移时本轮无效。所有公开评测均可在没有私有数据时独立重跑。

```bash
set -eu
umask 077
py=.venv/bin/python
run=$(mktemp -d)
"$py" -m pytest -q checks/test_eval_next_audit.py
"$py" -m probes.context_eval_next legacy --out "$run/legacy.json"
"$py" -m probes.context_eval_next replay --out "$run/replay.json"
```

- legacy 先按 development 校准，使用原 context_handoff.run_brief 实际预览 40×32 次。同条件直筛仅适用于原题的预验证干净池。对比选包和预览两种字段集合。旧值和证据来自共享合成记录，不能检验真假。两条多合格卷需求为旧公开确认集 B21 和 B27，均漏必需项。原口径只核对必需字段覆盖。
- replay 使用同一批旧公开需求、候选内容和时点，改跑 R3.1，按需求成组。标签和需求编号只在决策外出现。fields_complete 对应旧口径。complete 另查字段值、凭证、整包范围、禁项与最小性。原标注只给三项硬需和一项偏好，其他字段按超范围保守处理，不能据此声称真实用户撤权。
- 对照共用触发、授权、凭证、包池、10/2 权重、稳定排序与最小投影。multi 与 single 实调 C1、C2、B、D2。hard 使用 C2 独立清单和整包门禁直接筛选，不要求存在合格卷。locked_hard 再固定多卷胜出后的清单、偏好与停机状态，单独检查第二轮等价性。fixed 要求场景前三字段，仍按本次清单裁剪。direct30 与 matched 放宽硬条件覆盖，分别按 30 分和开发集输出数最接近的冻结阈值截断。阈值相同则两臂重复，实测输出数可能不同。old_interpreter 只换 C1 的新旧指令解释器，保留 C2 和其余算法，目的差异可传导到触发。
- generation 在同一触发和 C1 解释下，对比 R2 make_plan 与新提案器的自然硬需集合。旧卷没有单独的偏好题，适配时保留与硬需不冲突的推断偏好。两者用 R2 外部卷复核器 rank_pool 复核。再将同一组新卷交给新复核器，检验准入与排序的合并影响。among_emitted 只以建卷触发为分母。所有 eligible 计数在原生最终核验之前。full_match_including_bonus 额外核对偏好。
- trigger 按 emit 或明确 stop 判为检测，clarify 单列且不算确认检测。延迟为本机单次墙钟耗时。multi_decision 累计双读、触发、多卷与 D2，按完整单次请求计入每池，不含供给、网络和下游耗时。重复使用计划会共享部分计时。
- posthoc_supply 在揭盲后独立穷举给定池中的有效覆盖包，不参与预测。no_action 为无需再处理，no_solution 为应处理但没有合规覆盖包。wrong_package_given_pick 只在入选时统计错包。trimmed 为原包合格而裁剪后漏硬需。禁项、失效凭证、范围错误或重复交付使对应代理效用置空并阻断。实际接收、业务成功、纠正、计费和服务时延缺失时不评分。
- multi_minus 报配对差，正号表示多卷数值更高。区间按预登记整组重采样，分场景等权。both、trial_only、control_only、neither 分别为双输出、仅多卷、仅对照、双无输出。共同输出字段按集合比，值与凭证只比交集，winner_differs 含单方无输出。复用有限包池不能外推人群效应。所有概率差均为每池比例，换算百分点乘 100。

## 私有批次

仅由独立协调员在获准的私有目录执行。当前合成批次及逐题预测不随仓库分发。控制人先封存两个 JSON 数组原始字节的 SHA-256，另行保留登记、策略和预测摘要。每步新进程，隐藏文件必须在仓库外且直接父目录权限为 0700。每轮新输出目录。下列变量由协调员按已登记摘要和授权文件设置。

```bash
set -eu
umask 077
py=.venv/bin/python
run=$(mktemp -d)
anchor=$("$py" -m probes.context_eval_next freeze --inputs-sha "$INPUT_SHA" --labels-sha "$LABEL_SHA" --out "$run/lock.json")
printf '%s\n' "$anchor"
# 核验并另存 lock 摘要后方可预测
pin=$("$py" -m probes.context_eval_next predict --lock "$run/lock.json" --anchor "$anchor" --inputs "$INPUTS" --out "$run/predictions.json")
printf '%s\n' "$pin"
# 独立登记 pin，直到此处才开放标签
"$py" -m probes.context_eval_next score --lock "$run/lock.json" --anchor "$anchor" --inputs "$INPUTS" --labels "$LABELS" --predictions "$run/predictions.json" --predictions-sha "$pin" --out "$run/summary.json"
```

输入行只放 task 和 pools。task 是原生 Task，自由文本，count 为 50。pools 是四个各至多 24 个 Candidate 的有序数组，本次每池含一条错范围和一条错凭证负控。标签按相同次序，含 scene、group（合成用户）、required、optional、forbidden、trigger、facts。facts 将键映射到 [当前值, 有效证据数组]，本轮每字段仅一条合法证据路径。模拟用户标识仅用作原生权限范围，新旧指令或上次时点按 Task 合同输入。不向线上路径注入隐藏编号、标签、用户评价和事后分数。预测含本机计时，同一策略复测时输出文件摘要可变化。新题用于修订后必须另起新批。

## 实际链路交叉检查

在评测主对照以外，through_local_preview 对每一对多卷和候选池调用 `context_flow.run`，显式替换为绑定当前任务的同池 Batch，在任务时点经 E 复核。核对计划摘要、入选包、状态和预览值。协调器保留默认场景上限，读者禁项取并集，stop 映射 abstain，skip 映射 unchanged。仅作交叉核查，裁剪后直接比较，不重复计入效应样本。不调用商家模拟入口，不使用 D1 自然候选供给，不含晚到更新、落库或真实发送。各臂比较均止于 D2，以免把下游服务差异归为选卷效果。这组结果无法估计线上业务收益。
