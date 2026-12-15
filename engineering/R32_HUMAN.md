# R3.2 第一轮选卷的独立标注交接

**当前没有真人标注结果。** 这批 7 题来自五类公开合成场景，供演练分发、收回和仲裁。每题要求标注员从指令、可见事实、有效时间和历史变化独立判断本次应考什么。标注员看不到候选卷、评分、模型输出、程序参考和另一位标注员的答案。材料包含早餐、打车、健身、购物和会议，另设目的不清和缺少证据的情形。撤权示例移除了旧值。所有记录编号仅在题内有效。

## 协调员先做一次空表检查

在源码根目录执行以下命令。程序复用 `dbe.review` 的严格读写、原件摘要和新目录机制。它不调用在线服务。每次生成都会重新分配随机编号，输出目录不能已存在。

```bash
py=.venv/bin/python
run=$(mktemp -d)
"$py" -m probes.r32_human prepare --out "$run/blank" > "$run/registration.json"
anchor=$("$py" -c 'import json,sys; print(json.load(open(sys.argv[1]))["anchor"])' "$run/registration.json")
plan="$run/blank/plan.private.json"
"$py" -m probes.r32_human assess --plan "$plan" --anchor "$anchor" \
  --a "$run/blank/A.json" --b "$run/blank/B.json" --out "$run/empty-check"
```

保留 `registration.json` 和 `plan.private.json`，将计划摘要独立登记到受控记录中。两位标注员只分别领取 A.json 或 B.json。空表应返回 `incomplete`，配对完成率为 0，一致率为 null，真人验证数为 0。不要把空白算成双方同意。

## 标注员如何填写

只填写 reviewer 和每个 answer。使用不含个人信息的本批匿名代号 alias，如实填写 independent 和 prior_exposure。不能独立作答或已提前看过待标题目、参考、他人判断时，应停止并联系协调员更换人员。

| 栏目 | 填写方法 |
|---|---|
| trigger | start 首次出卷，refresh 只更新参考，replan 重新组卷，stop 停止，skip 跳过，clarify 需要向用户澄清，unresolved 标注员无法裁定 |
| required、preferred、forbidden | 填 packet.fields 的键名数组。明确为空用 []，未填写保留 null。硬需和偏好不能重叠。业务真正需要但未经允许的字段可以同时出现在硬需和禁项 |
| facts | 为以上三组的并集逐项填写 status、value 和 evidence。证据是当前 packet.records 的 ref 数组，不允许重复或跨题引用 |
| status | known 已知，missing 缺证，conflict 冲突，withheld 禁用，unresolved 无法裁定。已知须提供值和依据，冲突至少提供两条依据，禁项只能禁用或无法裁定。除已知外 value 均为 null |
| note | 简述判断理由，尤其说明变化如何影响出题。不得记录真实身份、已撤权限下的旧值或其他题目内容 |

证据示意使用虚构字段，不对应本批题目。

```json
{"trigger":"refresh","required":["example"],"preferred":[],"forbidden":[],"facts":{"example":{"status":"known","value":"样例","evidence":["R2"]}},"note":"时点内收到同一字段的新确认，原任务目的保持不变。"}
```

## 配对、仲裁和留存

协调员分别接收两份原始文件，保存为 `$run/returns/A.json` 与 `$run/returns/B.json`，不要重排或改写。运行下列命令进行协议演练。

```bash
"$py" -m probes.r32_human assess --plan "$plan" --anchor "$anchor" \
  --a "$run/returns/A.json" --b "$run/returns/B.json" --out "$run/paired"
```

两份答卷都完整且存在分歧或无法裁定时生成 `paired/C.json`。只把这份空表交给第三人，回收为 `$run/returns/C.json`。同一人不能兼任仲裁员。仲裁任务与 A、B 原件摘要绑定，任一文件发生变化必须重新配对。没有争议时无需第三份答卷。

```bash
"$py" -m probes.r32_human assess --plan "$plan" --anchor "$anchor" \
  --a "$run/returns/A.json" --b "$run/returns/B.json" \
  --arbiter "$run/returns/C.json" --out "$run/final"
```

`summary.json` 按题计数。pair_completion 为双方均完成的题数除以 7。exact 和 agreement 以双方完成题为分母，归一化字段与证据顺序后比较，不比较自由理由。两人都选择无法裁定可以计入一致，但仍须仲裁。仲裁仍无法裁定时保留 unresolved。保留 `decisions.private.json` 中的原件摘要、争议题号和暂定标签，题号从计划中第 0 项开始。禁止回写本次出卷过程。

## 身份核验边界

默认模式只检查声明和代号冲突。两人都填完也只能取得 submitted_unverified。正式受控交接时，协调员须另行核验人员身份、独立性和排除条件，给配对及仲裁命令追加 `--require-signatures --roster <登记文件> --roster-anchor <独立留存的原始文件SHA256>`。注册表是协调员保存的 JSON 对象，配对含 A、B 两个键，仲裁含 A、B、C。每个值按以下约定由登记方准备。

- subject 为由登记方分配的唯一人员代号，active 为有效状态，not_before 与 expires_at 为 Unix 秒，左闭右开。
- public_key 是已登记的 Ed25519 公钥，使用 64 位小写十六进制。signature 是对此人原始答卷 SHA-256 的 32 字节摘要进行签名的结果，使用 128 位小写十六进制。登记方在核对预先登记的公钥、授权期限和答卷签名后独立留存注册表摘要。
- 缺少必需注册表、签名不符、身份失效、人员或公钥重复、修改题面、串批都会阻断，命令退出码为 2。退出码 0 只代表报告已生成。签名只验证文件与登记公钥的对应关系，无法证明本人独立完成。程序始终保持 identity_proven=false、verified_human_reviews=0、holdout_verified=false 和 production_approved=false。

本工具仅包含公开样例，无法替代未见样本的真实双人标注。下一批应另行冻结经授权的新材料、抽样规则、评估阈值和业务结局验证方式。复测命令为 `.venv/bin/python -m pytest -q checks/test_r32_human.py`。测试中的程序标签和一次性签名只检查交接逻辑，不进入研究结果。
