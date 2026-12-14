# 本机 HTTP 适配器的配对复验

[试验程序](../probes/field_trial.py)使用公开合成数据，先冻结题目与请求上限，再按相同的签发版本比较规则基线、最后到达基线和 HTTP 答卷。适用于接入验收和回归。示例服务与规则基线共用答题实现，两者一致可以验证投递链路，不能证明独立产品的准确率或真实用户体验。

## 先复现实验

在仓库根目录执行，使用安装了锁定依赖的 Python 3.12。每次运行都要选择新目录。默认启动临时本机服务，即使父进程配置了 `DBE_SUT_URL` 也不会访问该地址。

```bash
PY=.venv/bin/python
dir="$(mktemp -d)"
"$PY" -m probes.field_trial plan > "$dir/plan.json"
pin="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["plan_sha256"])' "$dir/plan.json")"
"$PY" -m probes.field_trial run --out "$dir/trial" --plan-sha256 "$pin"
"$PY" -m probes.field_trial verify --out "$dir/trial"
```

`plan` 只生成并验证试卷，不调用考生。计划摘要按规范化 JSON 计算，绑定协议、系统代号、题目、场景族、种子、重复次数和预算。执行前可将其交给独立评审保存。未指定 `--plan-sha256` 时，运行仍先写入计划，但无法证明已做外部预登记。

[本次公开摘要](../evidence/field-trial-summary.json)记录 10 个场景族、种子 0、86 道不同的题。独立进程的示例服务收到 258 个 HTTP 请求，258 份服务回执均与考官记录匹配。每道题重复三次，86 道三次都通过。单轮规则基线通过 86 道，最后到达基线通过 49 道。单客户端回环耗时中位数 1.45 ms，P95 为 3.32 ms。只发布摘要，复验请使用上面命令新采集的完整目录。请求编号、时间和归档摘要随运行变化。

## 接入另一个获准的本机服务

1. 在独立进程实现[快照协议](runtime.md)，仅使用获准的合成试验环境。为每次试验指定一个专属的回执文件。文件初始为空或不存在，服务每次成功响应前落盘一行。不要把输出目录交给服务。
2. 每行 JSON 必须恰有 `invocation`、`request_digest`、`submission_digest`。第一项取请求头 `X-Invocation-Id`，后两项分别是请求和答卷规范化 UTF-8 JSON 的小写 SHA-256。规范化方式见[示例代码](../examples/sut/server.py)的 `canonical`。试验进程读取回执，既不代写回执也不采集服务原始日志。
3. 选择无敏感信息的版本代号。以下示例假设本机服务已获准、正监听 9077 且已配置写入相同的 `receipts` 路径。可使用单独终端以 `DBE_RECEIPTS="$receipts" .venv/bin/python -m examples.sut.server --port 9077` 启动示例服务。该文件只能用于一次试验。

```bash
PY=.venv/bin/python
receipts="$PWD/.local/vendor-run-01.jsonl"
export DBE_SUT_URL=http://127.0.0.1:9077/context
opts=(--system-id pilot-v1 --families dinner authorization --repeats 2
      --max-calls 36 --unit-micros 100 --budget-micros 3600)
"$PY" -m probes.field_trial plan "${opts[@]}"
# 核对计划，再把下行占位符替换为上一步获得的 plan_sha256。
"$PY" -m probes.field_trial run "${opts[@]}" --receipts "$receipts" \
  --plan-sha256 PLAN_SHA256 --out .local/pilot-01
```

只有同时给出 `--system-id` 和 `--receipts` 才使用操作员配置的 `http://127.0.0.1:端口/context`。只向被测服务发送通过校验的公开快照，禁止代理与重定向。系统代号来自操作员声明，尚无独立服务身份、进程隔离或模型版本证明。请独立运行此命令，避免与其他工作线程共用进程环境。

## 指标与失败处置

| 项目 | 解释 |
|---|---|
| `items`、`attempts`、`passed` | 不同题目数、HTTP 尝试总数、其中严格通过数。每题每轮至多传输一次，无自动重试。超时、格式错和 503 等仍计入分母。完整归档另包含两种基线各一轮。 |
| `all_passed`、`any_passed` | 分别是全部 k 轮通过和至少一轮通过的题数。可除以 `items` 获得比例。沿用 [τ-bench](https://arxiv.org/abs/2406.12045) 的重复可靠性思路，k 等于实际重复数。每轮按同一顺序调用，不推断相互独立。 |
| `answer_changes`、`outcome_changes` | 多份有效答卷的规范化摘要不同的题数，以及通过与失败并存的题数。等价引文也可能改变答卷摘要。缺答单列为错误。 |
| `vs_rule`、`vs_latest` | 每个 HTTP 结果与对应题目的基线结果比较，各自记录胜、负、平。重复比较同一个基线值，不增加独立场景数。 |
| `latency_ms`、`estimated_tokens` | 客户端调用耗时，包括失败项，按最近秩计算 P50、P95。分方向按字节数除四向上取整估计令牌数。这里无法测量事件进入真实产品后多久可检索。 |
| `estimated_micros` | 计价参数须成对提供。按固定的每次尝试单价计算总价，单位为指定货币的百万分之一。不提供时为 null。未对接供应商结算或验证服务内部调用。 |

默认调用上限为 512，最高 2,048，重复次数为 2 至 10。总尝试次数或估算总价超过预算时，在任何投递前终止。需要额外服务额度或限流时，应由服务自身约束。若执行中断，保留已有材料，先核对服务回执和实际费用，再决定是否新建试验，程序不自动续发。

`run` 和 `verify` 的退出码相同。

- 0 表示每轮每题都通过、规则基线全对、无传输错误及已检测的越权披露，同时服务回执完整。该结论仅限此次合成回归。
- 1 表示试验记录可复核但至少一项未通过。先检查 `checks`、`receipts` 和各族的 `errors`。缺失、重复、额外、畸形或摘要不一致的回执均使验收失败。即使重判结果与原有失败一致，仍返回 1。
- 2 表示配置、计划、归档或重判无法验证。不要使用不完整的分数。回执文件限 4 MiB、4,096 行，每行最多 1,024 字节，超长行计为畸形。

[测试](../checks/test_field_trial.py)包含两种可复现实例。7 次成功加 7 次 503 且无回执时，14 份回执缺失，7 道题均出现结果波动。另一实例有 14 份完整回执，但第二轮只返回空字段，仍判定失败。

## 证据与离线重判

输出目录权限为 0700，包含计划 `plan.json`、完整试卷和答卷 `executions.jsonl.gz`、筛选后的回执 `service.json` 和汇总 `comparison.json`。原始服务回执由操作员另行保存。试卷含参考答案，交付时只向评审开放。可将 `run` 输出的 `comparison_sha256` 存入独立受控的审计记录，并执行下列复核。

```bash
.venv/bin/python -m probes.field_trial verify --out .local/pilot-01 \
  --sha256 COMPARISON_SHA256
```

参考 [Inspect 的重评分流程](https://inspect.aisi.org.uk/scoring.html)，复核从合成配方重建签发内容，校验归档摘要、公开请求、判分、题目顺序与分母，重新关联服务回执并重算报告。不会启动考生或访问 HTTP。采集期使用一次性签名密钥，不随包交付。离线复核依赖独立保存的汇总摘要固定证据，未固定时只检查内部一致性。此流程不能替代独立签名的服务回执、外部盲测或商用部署验收。

## 在 CI 比较两个候选版本

分别采集旧版和新版的完整归档，保留两次运行时输出的 `comparison_sha256`，从独立的受控记录向 CI 传入摘要。旧版即使有判错，只要材料可核验且规则对照正确，仍可作为比较基准。仅凭公开摘要无法逐题比对。

```bash
.venv/bin/python -m probes.compare_trials \
  --base .local/pilot-01 --base-sha256 "$BASE_SHA256" \
  --candidate .local/pilot-02 --candidate-sha256 "$CANDIDATE_SHA256"
```

[比较程序](../probes/compare_trials.py)先离线重判两份归档。除候选代号外，发布摘要、任务、种子、重复次数、预算及其他计划项必须一致。两次运行不能复用调用编号。按场景族、同一题和从 1 开始的轮次配对。轮次用于定位差异，未固定外部模型的内部随机数。

输出 JSON 中，`regressed`、`improved` 和 `both_failed` 分别统计从对变错、从错变对、两次均错的题次。`details` 逐题列出相应轮次、两版的结果波动、答卷摘要变化、错误轮次及各轮授权违规次数。两个版本总分相同也会保留全部退化记录。输出不含题面、答卷原文或真实服务地址。

- 0 表示新版本通过本次严格合成验收且无退化。答卷摘要变化但每次均正确时仍报告变化。商用放行还需独立盲测和生产验证。
- 1 表示可比较，但候选发生退化或仍有失败。另一个题目的改善不能抵消失败。
- 2 表示无法比较。摘要、计划、归档、调用独立性、服务回执或规则基线不符合条件时不做排名。若回执缺失，检查返回的回执统计、传输错误与 `diagnostics`。

[配对测试](../checks/test_compare_trials.py)用真实回环 HTTP 服务模拟两份各通过 17/22 题次的答卷。新版退化 1 次、改善 1 次、延续失败 4 次，记录 1 次授权违规并返回 1。修复全部旧错后返回 0。
