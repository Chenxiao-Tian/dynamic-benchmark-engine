# Totem 内部 Context 选卷与交付复核

本分支提供评审工具、有限规则和合成回放。所有入口仅给内部集成人员。无真实应用登录监听、线上连接器、业务发包、自动训练或生产授权。现有门户需要内部部署和鉴权。C 端不应能访问控制面。只在已授权场景中将最终最小化的 delivery 交给下游适配器，本版本没有这样的线上适配器。

## 本地运行

在仓库根目录用 Python 3.12 执行 make setup 和 make demo。打开 http://127.0.0.1:8000/#context 。无配置时仅允许本机演示。左侧「Context 选卷」可以编辑合成任务、改变候选数、切换场景、模拟交付前撤权，查看两次筛选的得分与依据。只读 HTML 通过 make context-replay 生成，内嵌 5 个业务场景 × 6 个变体 × 两种复核，共 60 个预计算回放。它没有联机编辑功能。

联机工作台在预览下方提供「人工核对考点」。用合成指令“请帮忙安排一下”测试待澄清状态。在健身场景把训练地点、音量约束和参与人数设为必需、可用器材设为偏好，选择「按确认条件重测」。原指令保留供对照，重测只提交本次结构条件。改写原文或切换场景、变体会清除人工设置。这个演示只控制字段范围，不能代表确认了源记录的值，更不能改变授权。手工设置的效果不得混入自动识别成绩。

原先五类回归为聚餐、会议、文档、报销和偏好。此次面向 Context 的五个演示为早餐配送、打车、健身、购物和会议，两个集合分别计量。未接入这些平台的在线服务。工作台沿用当前项目的样式，未核验受保护设计站点的最新企业 VI。

## 时序与边界

1. 可信调用方提供已校验的 principal、recipient、purpose、entity、事件、用途及整秒时间。可读取当前任务的记录必须显式包含 principal/recipient/purpose，不能使用通配符。服务不凭文本生成权限。预览接受审核者提供的假设数据，不能视为外部数据的真实性证明。接入生产前需由身份及授权服务独立核实授权范围、数据来源、有效时间和撤回状态。
2. login、task_start 在有明确当前需求时建首卷。只有登录时返回 clarify。event、timer、goal 需要 previous_at，在两个快照之间比较依赖值、证据、可见性和需求。goal 还要提供之前的指令。无关或重复事件给出 unchanged，不会发包。计时事件需由上游定时输入。服务不会主动轮询。
3. 能提供已确认条件时传 requirements，包括 source、confirmed_at、required、optional、forbidden 和仅用于核对必需项的 expected。时间必须不晚于快照。不得同时输入自由文本和结构化条件。旧条件同理传 previous_requirements。字段冲突、来源冲突、缺证和过期不会被偏好得分掩盖。不能通过更换需求抬高记录授权。
4. 自由文本解释器只识别有限的中文维度。已知时长、地点和器材的不一致会要求澄清，不能验证任意语义或所有字段约束。它不把聊天内容自动改写成凭证。维度识别给出可供核查的建议。上线前对重要决定需独立确认和实际业务验收。
5. 主动组卷的首选提案为推断的最小必需集合。其余提案来自八维非空子集，优先同尺寸，按固定摘要排序。每个命中加 10，额外项扣 4。漏必需、含禁项、无可用凭证直接淘汰。场景模板逐个检查，最终卷在冻结时点用 DBE static 编译并做原生准入，参考来自独立原始事件重建。每张提案是一道多字段复合题。多卷用于诊断，它们并非 50 次模型采样。此规则下 1 卷和 50 卷必然同选。
6. 也可在 Task.proposals 提供至多 count 张外部候选卷。id 不重复，fields 为必考、bonus 为偏好。只接受受控题干，可省略 question 由服务器渲染。题意不符、含禁项或无凭证、少考必需项、将偏好变硬需、添加无关偏好均不准入。可行卷比较 10 × 必需命中 + 2 × 偏好命中 − 考点数。相同得分按稳定字段和 ID 排序。所有候选都不合格时拒选。这个入口不接收作答分数。
7. 第二轮检查候选包的四项主体范围、所有字段、值与逐项证据。即使错项不在试卷上也拒绝。通过者每项必需计 10、偏好计 2，同分先取字段少的，再按字段名和标识稳定排序。没有符合条件的包则拒选。交付前使用 recheck_at 和 updates 再复核整包，任何入选字段失效即拦截。被撤回字段从复核视图移除旧值与凭证。仅输出本任务必需项与获选的有效偏好。最终 delivery 以外的字段均为内部评审数据。
8. 如需先发起选卷再运行下游，提交 plan 后将 decision_id 原样放入 preview 的 expected_plan_id。服务端重新编译，摘要不符时拒绝。该值用于一致性校验，不证明调用者身份。API 为无状态模拟，未托管在线时钟、真实推送、跨请求记忆或持久反馈。

## HTTP 协议

完整类型见 engineering/schemas/openapi.json。所有路由前缀 /api/v1/context，须 reviewer 或 admin，viewer 无权。现有生产配置与授权边界参见 OPERATIONS.md。传输只允许测试所需的合成信息。

| 路径 | 请求 | 用途 |
|---|---|---|
| GET /catalog | 无 | 读取场景与预置变体 |
| POST /demo | Demo | 运行内置合成情景 |
| POST /plan | Task | 不看候选包独立选卷，等待时状态 waiting |
| POST /preview | Preview | 逐包验收，返回 ready、blocked、abstain、unchanged 或 clarify |
| POST /feedback | ReviewBatch | 独立事后标注、配对比较及代价敏感性分析 |

POST /demo 可传 confirmed 字段映射代替 brief，值为 required、optional、forbidden 或 ignore，至少一项 required。服务按固定场景次序规范化，默认未指定的项不使用。它与业务 plan 的 requirements 不同，仅模拟评审输入。示例为合成复核，未对真实业务写入。

~~~json
{"scene":"fitness","variant":"update","confirmed":{"place":"required","noise":"required","partner":"required","equipment":"optional"}}
~~~

运行中的本机示例，使用完整的演示输入发两次请求。

~~~python
import httpx
from dbe.context_demo import fixture
from dbe.context_types import Demo

base = "http://127.0.0.1:8000/api/v1/context/"
body = fixture(Demo(variant="switch")).model_dump()
plan = httpx.post(base + "plan", json=body["task"]).raise_for_status().json()
body["expected_plan_id"] = plan["decision_id"]
result = httpx.post(base + "preview", json=body).raise_for_status().json()
print(result["status"], result["delivery"])
~~~

五种 profile 的接收方与用途在 dbe/context_profiles.py 固定。可用原例修改来源与候选以做独立联调。外部卷使用下面的输入示例替换健身 update 的 task.proposals。使用者仅需提供试卷的考点和可选加分项。

~~~json
[
  {"id":"A","fields":["minutes","place","equipment"]},
  {"id":"B","fields":["minutes","place","equipment"],"bonus":["format"]},
  {"id":"C","fields":["minutes","place","equipment","format"]}
]
~~~

B 卷覆盖硬需并测试偏好，A 卷只有硬需，C 卷把提示偏好误作硬条件。顺序打乱、候选包数量变化都不应影响选卷。没有提示也可通过 B 卷。

## 反馈与收益

反馈输入独立于上述两轮，不参与当前决策。样本 ID 用随机编号，禁止录入真实个人信息。控制组与实验组必须在同一请求下并列。每条输入需有独立业务依据，任务效果未知时省略 success。示例仅用于演练。

~~~json
{"records":[{"id":"sample01","required":["place","noise","partner"],"forbidden":["steps"],"trial":{"paper":["place","noise","partner"],"status":"delivered","fields":["place","noise","partner"],"success":true},"control":{"status":"abstain"}}]}
~~~

默认成功 +1、缺项或任务失败 −1、拒选 −0.2、超时 −0.5。可分别计纠错次数、延时与费用。遇禁项单列阻断，缺必需反馈时不生成完整批次奖励。不自动训练、不凭考生表现回选当次考卷。默认权重仅为演示假设。实验中的字段齐全度代用指标与实测业务反馈分开。

## 复核与采用条件

- make context-check 重新计算计时压力、三个语料分组的同池对比、完整交付预览，再与 evidence/context 内的冻结结果比较。全程仅使用合成数据。默认复核路径写入新临时目录，不覆盖证据。
- checks/fixtures/context_development.json 共 20 条。context_blind.json 为第一批 40 条，V1 冻结后首测，V2 已用于回归。context_confirm.json 为第二批 40 条，V2 冻结后首测。两批相同编号不代表同一个意图。标签均为隔离编写的合成样本，没有独立真人盲评。每条复用 32 个候选池，每池从 70 种四字段包抽取 24 个。试卷结构与包的组合均简化，不能按独立用户估计。
- 第二批原始候选包完整为 649/1,280，最小化后最终预览完整 640 次、缺项 122 次、拒选 358 次、待澄清 160 次。同信息的 30 分阈值直排按同样最小化得到完整 700、缺项 257、无输出 323。强制选卷少 135 次缺项，同时少 60 次完整交付。不同代价假设可能改变判断。保留直接排序对照，不支持立即切换线上路径。
- 重点失败包括刚强调需要延续的历史条件被丢弃、隐含禁止动作未被识别、偏好被升级成硬需。确认集一旦用于修正必须转为回归集。进入线上试点前须独立留出真实任务，由两位评审与仲裁人核对，分租户及用途测试最终收益、不可见字段误交、投诉、延迟、成本与恢复能力。缺少这些证据时，不允许对外宣称用户受益。
- 参考 [AutoBencher](https://proceedings.iclr.cc/paper_files/paper/2025/hash/eb216114f3eaad22506fd1bc7bbff0ca-Abstract-Conference.html) 的目标显式化、[ToolSandbox](https://arxiv.org/abs/2408.04682) 的中间和最终状态评估，以及 [LongMemEval](https://github.com/xiaowu0162/LongMemEval) 的时点与历史分离。权重、约束与数值均为本项目的实验设计。
