# 独立标注与争议仲裁

本流程让两名标注员各自给出状态、值和字段证据。出现分歧时，由第三人独立判断。最后才把已裁定的答案和程序参考对照。默认材料来自十个公开合成场景族，共 **91 个快照、138 个字段**。目前已验证程序流程，已核实的外部真人标注数仍为零。

**只处理获准交给标注员的合成场景。** 同一人收到整批乱序快照，可以看到某个字段在撤权前的历史，也可能先看到较晚的题。本流程适用于离线参考质量审计。它无法检验逐时推送的保密性、真实数据删除或考生记忆。开测前由协调员核实语料权利、题面与原文没有答案提示、人员相互独立、申报过往接触情况。请勿将整批目录发送给标注员或被测系统。

## 协调员的操作步骤

在仓库根目录使用 Python 3.12 与项目依赖。每个阶段必须写入一个新目录。命令返回 JSON 摘要，示例用同一个 shell 读取摘要。实际评审时应在每阶段结束后将摘要存入团队独立控制的只追加记录，并从该记录核对下一阶段所需的散列值。存在工作目录内的副本只便于演示。

### 1. 冻结计划，交付两份独立任务

```bash
set -eu
umask 077
mkdir -p .local
run="$(mktemp -d .local/panel.XXXXXXXX)"
py=.venv/bin/python
"$py" -m dbe.review prepare --out "$run/issued" > "$run/prepared.json"
cat "$run/prepared.json"
plan="$run/issued/plan.private.json"
anchor="$("$py" -c 'import json,sys;print(json.load(open(sys.argv[1]))["plan_sha256"])' "$run/prepared.json")"
mkdir "$run/returns"
```

- 将 [review_form.html](review_form.html) 下载到本机。每人只拿一份相同的 HTML 和分配给自己的 JSON。甲拿 `issued/A.json`，乙拿 `issued/B.json`。分别交接，避免互见。分配不同的匿名代号，并用独立渠道保管身份映射。
- 浏览器离线打开 HTML，选择个人 JSON，逐题填写。选择证据时使用 `event_id`，每项提交一组完整的可接受凭证。无法按照规则作判断时选择「无法裁定」并说明；确定没有事实时选择「未知」。页面支持草稿下载与重新打开，离开前核对下载是否成功。
- 独立记录标注时长、是否接触过题目或答案、是否独立完成。不得猜测这些声明。两份导出的提交文件分别保存为 `$run/returns/A.json`、`$run/returns/B.json`。原始提交应只读留存并在收件时独立登记 SHA-256。
- 若使用自己的编辑器，只修改 `reviewer` 和每题的 `answers`。状态取值遵循[协议](CONTRACT.md)，另允许 `unresolved`。未裁定的项须将值设为 null、引用留空并填写 `note`。

### 2. 对齐答卷，只将争议字段交给第三人

```bash
"$py" -m dbe.review compare --plan "$plan" --anchor "$anchor" \
  --first "$run/returns/A.json" --second "$run/returns/B.json" \
  --out "$run/paired" > "$run/compared.json"
cat "$run/compared.json"
pair="$run/paired/pair.private.json"
pair_anchor="$("$py" -c 'import json,sys;print(json.load(open(sys.argv[1]))["pair_sha256"])' "$run/compared.json")"
```

协调员核对两份原件的散列值与 `pair.private.json` 中的 `reviews[].file_sha256`。如有争议，仅将 `paired/C.json` 与离线页面交给不同的仲裁员。第三份任务只含争议字段所在的授权快照与对应空白栏，不含甲乙的身份、答案或理由。仲裁员须为每项裁决写理由，仍有歧义时保留「无法裁定」。将返回文件保存为 `$run/returns/C.json`。没有争议时不会生成第三份表。

### 3. 解盲并核查报告

```bash
set --
if test -f "$run/paired/C.json"; then
  set -- --arbiter "$run/returns/C.json"
fi
"$py" -m dbe.review finalize --plan "$plan" --anchor "$anchor" \
  --pair "$pair" --pair-anchor "$pair_anchor" "$@" \
  --out "$run/final" > "$run/summary.json"
cat "$run/summary.json"
```

`final/report.private.json` 含完整对照、逐族计数、争议裁决、原始答卷散列值、匿名声明与自报总秒数。先核对第三份原件和报告摘要，再复查所有分歧、参考待复核及未裁决项。对同一组归档输入换一个新输出目录重跑，报告散列值应相同。不要把解盲后的修订混入原批次。改变规则或语料后应另开一批，并记录再次接触情况。

## 新语料与预登记

另备一个 UTF-8 的 JSON 数组，每项遵循 [Scenario 合同](CONTRACT.md)，场景 ID 唯一。冻结文件后计算原始字节 SHA-256。在协调员保管的独立预登记 JSON 中填写以下四项，在查看结果前登记方案和散列值。

| 字段 | 要求 |
|---|---|
| `study_id` | 可追溯的研究编号 |
| `scenarios_sha256` | 原始 JSON 文件的 64 位小写十六进制 SHA-256 |
| `selection` | 抽样范围、单位、纳排规则及与开发集隔离的方法 |
| `decision_rule` | 预先确定的一致性要求、争议处置和暂停条件 |

将第一步的 `prepare` 命令加上 `--scenarios path/to/scenarios.json --preregistration path/to/registration.json`。每批 1 至 100 条场景、至多 1,000 个时间截面，每个文件上限 16 MiB。大样本须事先拆批，给出全量纳入和合并分母的方案。外来数据统一标为 `submitted_synthetic_unverified`。报告列出与公开开发集同名的家族；改名无法证明未被使用过。文件中的自然语言判据由负责人审核，程序不会据此放行。

## 统计定义和局限

- 取各场景固定时点与当时可见投递、已知生效及失效时点的并集。合并同秒事件，知识时间与有效时间相同。仅导出[公开快照](../dbe/oracle.py)，隐藏投递不会单独增加题目。快照日程不依赖检测器调用、题目是否通过、程序参考或考生答卷。公开投影本身复用了引擎，无法据此排除投影错误。逐投递账本和这批快照的分母不同。
- 甲乙的状态、值、证据集合完全相同才计入 `agreement.exact`。不同合法证明也先交第三人核实。双人都选无法裁定仍进入仲裁。`status_kappa` 为双方均可裁定的配对状态 Cohen κ，不衡量字段值或证据；没有可比较项或期望一致率为 1 时返回 null。
- 最终状态、值及任意一条完整合法证明均一致才计入 `reference.matches`。仲裁仍未决计 `unresolved`，其余涉及参考自身待复核标志的项目计 `oracle_review`，明确相异计 `mismatches`。四类之和等于全部字段，`match_rate` 始终以全部字段为分母。程序与标注不一致时需调查两方，不能据此直接认定谁有误。重复快照共享同一历史，不能当独立同分布样本估算真实准确率。
- 分配凭据、校验和和代号用于识别串批、遗漏与修改。只有外部独立保留的散列值才能核对文件变更。代码会拒收重复键、改写快照、缺失项、重复或不可见的凭证、重复代号、无理由的仲裁、计划及答卷摘要漂移。文件无法证明谁实际填写、是否串通、预登记时间及独立性。标注费用和真实计费需另外采集。报告固定保留 `verified_human_reviews=0`、`holdout_verified=false`、`production_approved=false`。
- 复测使用 `.venv/bin/python -m pytest -q checks/test_review.py` 和 `DBE_CHROMIUM="$(command -v chromium)" .venv/bin/python -m pytest -q checks/review_browser.py`。测试答案明确由程序参考构造。其作用是验证交接、仲裁、浏览器往返和对照计算，不能用于估计标注一致性或外部质量。
