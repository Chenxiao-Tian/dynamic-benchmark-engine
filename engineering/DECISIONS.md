# 依赖决策与复用边界

2026-12-12 · 本地合成试验 · 代码审阅与运行证据分列

## 01 · 先保留两条基线

| 既有资产 | 决定与依据 | 复核入口 |
|---|---|---|
| [Python 交付分支 21a0ced](https://github.com/Chenxiao-Tian/totem-benchmark/tree/21a0ced45eb19a5bed2b496a7aa6546c9e5fbe88) | 保留 1.5.0rc1 的命令、10 组 temporal 剧本、盲审交接、campaign 审计和恢复工具。复用有界 POSIX 标准流和 temporal_protocol.canonical 规范序列化。[365 项历史回归通过](../evidence/python-legacy.txt)。旧格式的事件已包含动作和字段，时间截面只有一个，不能用旧分数证明新系统的变化识别能力。 | [协议](https://github.com/Chenxiao-Tian/totem-benchmark/blob/21a0ced45eb19a5bed2b496a7aa6546c9e5fbe88/docs/TEMPORAL_CONTEXT_PROTOCOL.md) · [历史报告](https://github.com/Chenxiao-Tian/totem-benchmark/blob/21a0ced45eb19a5bed2b496a7aa6546c9e5fbe88/reports/commercial_readiness/REPORT.md) · `python -m unittest discover -s tests` |
| [main 22998af](https://github.com/Chenxiao-Tian/totem-benchmark/tree/22998af4c1a2ba11a9c1023db50686a0519b9e35) | 保留 1.2.0 之上的 Context Lab。原 [generateCandidates 和 execute 路径](../demos/context-lab/dist/engine.js) 都遍历已有计划。[19 项基线用例通过](../evidence/context.tap)，但[切断检测仍执行 25 项](../evidence/legacy.json)。新路径以签名发布包为调度依据。 | `node --test demos/context-lab/tests/engine.test.cjs` · [说明](../demos/context-lab/README.md) |
| [费用分支 4801d76](https://github.com/Chenxiao-Tian/totem-benchmark/tree/4801d76) 和 [CI 分支 9e045e2](https://github.com/Chenxiao-Tian/totem-benchmark/tree/9e045e2) | 均已合入两条基线。保留既有领域测试与 CLI 安装检查，新域单独检测证据、版本和重复送达。 | `git merge-base --is-ancestor 4801d76 21a0ced` 在含历史的本地仓库运行 |

本仓库按 [MIT](../LICENSE) 开源。保留同一作者的兼容层，并在上表标明来源版本。下列第三方项目的链接是审阅快照。除明确列为运行依赖或单独报告的实验外，不分发这些项目的源代码、模型和数据，不把资料审阅称作框架接入。仓库许可证来自元数据及所列文件，数据集、容器、下载包和托管服务的授权需分别核验。

## 02 · 运行、计分和日志

首版用签名题单、受限公开请求和独立判分器。框架适配器须通过同题同预算对照、回执联接、日志泄漏检查和重判一致性检查，方可替换执行器。

| 代码 / 许可 | 可借鉴的机制 | 接入决策和风险 |
|---|---|---|
| [Inspect AI · 41bccc80](https://github.com/UKGovernmentBEIS/inspect_ai/blob/41bccc80779ba2d7c9ad32d93f3a02277439989f/src/inspect_ai/solver/_task_state.py#L426-L429) / MIT | [任务日志](https://inspect.aisi.org.uk/eval-logs.html)、模型适配和受控求解。TaskState 存在 target 和 metadata 属性。 | 只映射已脱敏的 Sample，严禁把参考塞进任务状态。验证一轮调用对应一次原始回执，再比较重试开销。 |
| [OpenAI Evals · 8eac7a7d](https://github.com/openai/evals/tree/8eac7a7de5215c907fbddc30efdaf316913eccdd) / README 声明 MIT，逐文件复核 | 样本注册和 completion 接口。 | 仅参考注册方式。不得把私有样本上传到公共注册表，单样本接口不能承担历史授权判定。 |
| [EleutherAI lm-eval · f50cdef2](https://github.com/EleutherAI/lm-evaluation-harness/tree/f50cdef2834b9df0abc6cf3fdc1f52a5987aaad6) / MIT | YAML 任务、少样本提示、模型抽象和结果缓存。 | 适合固定回归对照。跨时点缓存键至少包含身份、用途、材料摘要和模型版本。 |
| [DeepEval · 3c4c77eb](https://github.com/confident-ai/deepeval/tree/3c4c77eb4f368eb09d3128e54d494625622842d7) / Apache-2.0 | 测试用例与评估指标分离，便于 CI 断言。 | 本地采用确定性反例测试。模型裁判要先核对人判偏差与调用成本。 |
| [Ragas · 8c63f10d](https://github.com/vibrantlabsai/ragas/blob/8c63f10d500c44efbf24fdb9e2920de2104c321c/src/ragas/metrics/_context_precision.py#L251) / Apache-2.0 | IDBasedContextPrecision 以证据集合计算精度。 | 可作辅助检索指标。交换两字段的引文仍保留相同 ID 集合，故严格判分须逐字段核验。 |
| [LangSmith Python · 26858af1](https://github.com/langchain-ai/langsmith-python/tree/26858af19ab982ca684f379df9da246aa1b89693) / MIT | [数据集、运行与评估器](https://docs.langchain.com/langsmith/evaluation)可对应发布、逐次调用和判决。 | 旧 langsmith-sdk 仓库已归档。只计划导出脱敏摘要，托管追踪需额外数据授权。 |

## 03 · 环境、任务与执行隔离

| 代码 / 许可 | 可借鉴的机制 | 接入决策和风险 |
|---|---|---|
| [EnvScaler · 7ab81e55](https://github.com/RUC-NLPIR/EnvScaler/tree/7ab81e557c5992d62d4533e81bfec3d2ca0ae24b) / MIT | SkelBuilder 建模业务规则，ScenGenerator 生成初态、任务和程序检查点。 | 后续仅导入通过审查的声明式配方。生成的程序既不能自动获得执行权限，也不能自行证明参考正确。 |
| [AppWorld · 42b5bcf3](https://github.com/StonyBrookNLP/appworld/tree/42b5bcf3cd334fee33f0c37c02070a9f5807add5) / 公开部分 Apache-2.0 | 每题独立应用状态、API 和终态验证。 | 可用于将来的执行轨。受保护包另有授权与加密再分发限制，不导入。 |
| [τ²-Bench · d9222900](https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/docs/evaluation.md) / MIT | 数据库、工具轨迹和交流可分开核验。 | 保留回执与状态证据的区别。多轮用户模拟留在执行轨，避免对话方差污染上下文测量。 |
| [ToolSandbox · c8571d78](https://github.com/apple-aiml-research/ToolSandbox/tree/c8571d7854316d2e1c5f288e59fe1e34e53f6dd1) / Apple 自定义条款 | 可按前置关系验证轨迹中的关键状态。 | 采用可达性和禁止行为的测试思路，避免只判最终值。 |
| [AutoBencher · a05be9f1](https://github.com/XiangLi1999/AutoBencher/tree/a05be9f1f776e4658de77e28c6bf22606cea01ab) / 未确认 | 根据主题发现原题之外的薄弱点。 | 覆盖规划只看开发数据和任务目标。按考生成绩寻题会改变总体分布，需独立实验。 |
| [SWE-bench · 02e7a74f](https://github.com/SWE-bench/SWE-bench/tree/02e7a74ffd0b707aab73d203fe87bdc7c76afc8e) / MIT | 隔离复现环境并执行回归测试。 | 参考可执行验证与失败归因。每题构建容器会提高启动成本，保留给外部代码轨。 |
| [Harbor · b349581d](https://github.com/harbor-framework/harbor/blob/b349581d8f0385cb90cecd680818956f5c2a0136/examples/tasks/separate-verifier-environment/task.toml) / Apache-2.0 | 独立 verifier 环境、禁网和限额、按清单移交文件。 | 外围隔离候选。需要验证真实沙箱的文件、网络与清理边界，进程超时不能替代。 |

## 04 · 长期记忆与跨应用证据

| 代码 / 许可 | 可借鉴的机制 | 接入决策和风险 |
|---|---|---|
| [MCP-Persona · b510f5a5](https://github.com/wwh0411/MCP-Persona/tree/b510f5a5371c4524a58aeeb679c1ace845603e95) / 未确认 | 使用实体关系组织个人工具与模拟应用。 | 合成跨应用同一实体和干扰实体，拒绝调用真实账户。 |
| [MemSim · db9d5d55](https://github.com/nuster1128/MemSim/tree/db9d5d552d6cb1d859f692eb7e6c0fd6d61d3815) / 未确认 | 生成用户消息流和记忆问答。 | 可扩充延迟、干扰与稀疏度。须独立验证生成材料与参考。 |
| [P-ContextBench · ccc77a19](https://github.com/TruePersona/P-ContextBench/tree/ccc77a196aade3b286c24462b9ea6f5f843882f6) / Apache-2.0 | 由应用日志推断偏好，再评价个性化行动。 | 拆开事实层与行动层，偏好可能撤回或被新证据替代。 |
| [PerMemBench · 3b7454ba](https://github.com/yeonjun-in/PerMemBench/tree/3b7454ba70e93b3dcbb8a19bef663e59a024c626) / 未确认 | 跨用户、多会话和有限记忆下的选择性存储。 | 按人物与场景族分组，防止重复时点虚增有效样本量。 |
| [LongMemEval · 9e0b455f](https://github.com/xiaowu0162/LongMemEval/tree/9e0b455f4ef0e2ab8f2e582289761153549043fc) / MIT | 按会话与轮次标证据，覆盖跨会话更新和时序问答。 | 必须剥离 has_answer、answer_session_ids 等标注，单独检验“未知”。 |
| [LongMemEval-V2 · 2cc8c540](https://github.com/xiaowu0162/LongMemEval-V2/blob/2cc8c540bdb87fe6761629b585e727e1c4704520/evaluation/harness.py#L552-L598) / Apache-2.0 | 先从历史轨迹取得有预算的记忆，再交给回答器。 | 独立记录上下文体积和延时，避免把下游推理分数算入检索。 |
| [LoCoMo · 3eb6f2c5](https://github.com/snap-research/locomo/tree/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376) / 未确认 | [长对话与跨会话事件](https://snap-research.github.io/locomo/)。 | 用前缀一致性测试替换未来片段，事件出现时间和事实有效时间分别查询。 |
| [MemoryAgentBench · 53802608](https://github.com/HUST-AI-HYZ/MemoryAgentBench/blob/538026089d1a8a8eff05121d0db89b388f360eba/utils/eval_other_utils.py#L105-L116) / MIT | 增量互动和遗忘测试，部分任务使用子串匹配。 | 采用增量干扰与冲突对照。直接拒绝混列新旧值和附带否定的命中。 |

## 05 · 服务和基础设施的替换条件

| 代码 / 许可 | 可借鉴的机制 | 接入决策和风险 |
|---|---|---|
| [SQLAlchemy · c3c8a1f4](https://github.com/sqlalchemy/sqlalchemy/tree/c3c8a1f40d787ae9e693de7130454f491589daf9) / MIT | [连接池和方言](https://docs.sqlalchemy.org/en/20/core/engines.html)。 | 当前 SQL 较少，保留显式事务边界。若池化、查询构建和方言分支显著增长，在 Store 内替换。 |
| [Alembic · 412137ea](https://github.com/sqlalchemy/alembic/tree/412137ea52cd446ddfb97acdc6f68380eaa9b5e7) / MIT | [升级路径](https://alembic.sqlalchemy.org/en/latest/tutorial.html)与迁移分支。 | 多团队并行迁移后再评估。SQL 迁移须独立测初建、重复运行和旧库升级。 |
| [Valkey · 8522802f](https://github.com/valkey-io/valkey/tree/8522802fe32a9b92231c3a1dbf1592aa5722c753) / BSD-3-Clause | 缓存、短期计数与限流。 | 当前避免双写。若引入共享限流，可替换进程内计数，授权与任务最终状态仍由关系库决定。 |
| [Redis · 66622006](https://github.com/redis/redis/tree/666220065b7cd5073fde6d176dbd278b510c263c) / 随版本变化 | 缓存和工作队列。 | 按具体版本和模块核验许可。缓存失效或重复投递时不得产生额外正式判决。 |
| [Temporal · 33f8ae8b](https://github.com/temporalio/temporal/tree/33f8ae8b0e9623dd7ec8bb37414bcd45b2f47b34) / MIT | [持久工作流](https://docs.temporal.io/workflow-definition)与活动重试。 | 当前先用数据库租约。跨日人审和多服务补偿出现后，可将幂等活动移交 Temporal。 |
| [MinIO · 7aac2a2c](https://github.com/minio/minio/tree/7aac2a2c5b7c882e68c1ce017d8256be2feea27f) / AGPL-3.0 | 兼容 S3 的大工件存储。 | 该仓库已归档。先用本地持久化。规模增大时评估受维护的 S3 兼容实现，按租户分权并验证完整性。 |
| [OpenTelemetry · dafdd768](https://github.com/open-telemetry/opentelemetry-python/tree/dafdd76828eac5ee36c85a220b8bd3b2256984a9) / Apache-2.0 | [跨进程跟踪](https://opentelemetry.io/docs/security/handling-sensitive-data/)。 | 先用请求标识，后接采集器。禁止在属性里传原文、题解和令牌。 |
| [Prometheus · d1b193ef](https://github.com/prometheus/prometheus/tree/d1b193ef81573662daefb7d03f52f08eb9f25d11) / Apache-2.0 | [采集服务指标](https://prometheus.io/docs/practices/instrumentation/)。 | 保留低基数服务指标。不要用用户、试题或运行 ID 作标签，压测抓取开销后部署。 |
| [Grafana · d7c37f0b](https://github.com/grafana/grafana/tree/d7c37f0bb06361a4834cdbdea0fdc27f4cad8cf7) / AGPL-3.0 | 基于指标的值班看板。 | 暂用应用内查询与报告。部署多节点后再接入，另审插件权限。 |
| [MLflow · fe14524c](https://github.com/mlflow/mlflow/tree/fe14524ca2fba451a3a877251828977faad77912) / Apache-2.0 | 可追踪模型配置、工件与试验版本。 | 先保留签名清单和逐题证据。跨模型实验增加时只同步脱敏摘要，避免另存一套可读私有卷。 |
| [Docker Compose · 0efe3414](https://github.com/docker/compose/tree/0efe34149d01d05f05f33f176de96509a7eb4a3d) / Apache-2.0 | [多服务本地复演](https://docs.docker.com/compose/)。 | 集成环境可选。此机器无 Docker，未确认容器启动或隔离。生产调度可替换，须另审镜像、挂载、签名密钥和网络。 |

## 06 · 实际框架对照

- [Inspect AI](../probes/inspect_bridge.py) 的一个 Sample 对应整条合成事件链。使用受信求解器调用独立 HTTP 服务，再用原判分器检查冻结答卷。实测结果与边界见[复核记录](REVIEW.md)和[逐项日志](../evidence/inspect.json)。保留为可选的运行实验。
- [Meta ARE e51adc1c](https://github.com/facebookresearch/meta-agents-research-environments/tree/e51adc1c22a5fd3a1f047292fe13b4024f28dfbe)（MIT）仅在隔离子进程中执行核对过摘要的 time manager 和 priority queue。细粒度与粗粒度时钟的比较见[结果](../evidence/clock-and-intake.json)。未验证全套运行时、外部工具或生产调度。
- EnvScaler 的[导入检查](../probes/clock.py)把 50 条范围内材料隔离待审，隔离 644 个检查函数，新增独立验证义务为 0。没有运行生成模型或生成的程序。保留本地配方，外部材料导入与独立审阅需另行计量。

## 07 · 本地依赖记录

版本来自本次 Python 3.12.16 环境。单条记录的“验证”指向实际运行的检查或明确列出待测项，完整测试数见交付报告。版本和许可由安装元数据核对。若分发二进制或容器，需保留上游许可证、著作权和适用的 NOTICE 文件，并单独盘点传递依赖。下列选择均不要求传输样本给第三方。

| 版本、代码与说明 | 解决的问题、替代项和代价 | 验证与退出路径 |
|---|---|---|
| [FastAPI 0.141.1](https://github.com/fastapi/fastapi) MIT · [OpenAPI](https://fastapi.tiangolo.com/) | 控制面路由、依赖注入与 OpenAPI 支持。相较裸 ASGI 省去手写模型映射，升级时应比对校验错误和敏感字段。 | API 合约测试。保留同一 JSON Schema 可迁至其他 ASGI 路由器。 |
| [Pydantic 2.13.4](https://github.com/pydantic/pydantic) MIT · [模型](https://docs.pydantic.dev/) | 入口严格校验、时间归一和对象上限。纯 dataclass 需自建检查。重复反序列化成本随观察数增长。 | 模型、场景和 API 反例。模块端口使用 JSON，可切换其他校验库。 |
| [Uvicorn 0.52.1](https://github.com/Kludex/uvicorn) BSD-3-Clause · [部署](https://uvicorn.dev/deployment/) | 单进程开发服务器，避免重复启动后台任务。CPU 密集制卷会增加请求尾延迟。 | 浏览器服务启动测试。可用 Hypercorn，水平扩容前先拆出有租约的工作进程。 |
| [SQLite 3.53.1](https://sqlite.org/src/) 公有领域 · [事务](https://www.sqlite.org/lang_transaction.html) | 本地单机原子写入，无额外服务。并发写竞争和备份一致性需要实测。 | Store 迁移与恢复测试。迁往 [PostgreSQL](https://www.postgresql.org/docs/current/sql-select.html) 前复查事务锁、连接耗尽与并发领取。 |
| [psycopg 和 psycopg-binary 3.3.10](https://github.com/psycopg/psycopg) LGPL-3.0-only · [说明](https://psycopg.org/psycopg3/docs/) | 可选 PostgreSQL 驱动。远程往返增加延迟，二进制包的捆绑库另审。 | [PostgreSQL 16.2 实跑](../evidence/postgres.txt)覆盖迁移与服务，不推断线上容量。可将 Store 迁到 SQLAlchemy Core。 |
| [HTTPX 0.28.1](https://github.com/encode/httpx) BSD-3-Clause · [说明](https://www.python-httpx.org/) 和 [Starlette 1.10.0（宿主初测 1.6.0）](https://github.com/Kludex/starlette) BSD-3-Clause · [TestClient](https://starlette.dev/testclient/) | 本地 HTTP 契约测试省去进程启动，无法覆盖真实 socket 断连。初测存在 TestClient 弃用警告，客户端与 ASGI 版本需成组回归。 | API 测试加真实回环服务器交叉检查。可改为标准库 HTTP 客户端。 |
| [pytest 9.2.0](https://github.com/pytest-dev/pytest) MIT · [用法](https://docs.pytest.org/) 和 [Hypothesis 6.173.2](https://github.com/HypothesisWorks/hypothesis) MPL-2.0 · [属性测试](https://hypothesis.readthedocs.io/) | 样例加随机变换，发现边界失效并收缩反例。策略开销取决于例数。保留复现用例，避免只存内部数据库。 | `python -m pytest checks`。可降为 unittest 加冻结的反例。变更 MPL 文件时另核源代码义务。 |
| [Playwright Python 1.62.0](https://github.com/microsoft/playwright-python) Apache-2.0 · [操作指南](https://playwright.dev/python/) | 浏览器端覆盖 JS、交互、实际 HTTP 响应。二进制体积与主机库另计，单独核验 Chromium 许可。 | `python -m pytest checks/test_browser.py`。可用 Selenium 保持相同页面断言。 |
| [Ruff 0.17.7](https://github.com/astral-sh/ruff) MIT · [规则](https://docs.astral.sh/ruff/) 和 [mypy 2.4.1](https://github.com/python/mypy) MIT · [类型检查](https://mypy.readthedocs.io/) | 静态质量控制，升级可改变规则和类型推断，影响 CI 时长。 | 以交付报告中的实际检查范围为准。替换为其他检查器前固定规则、检查目录和失败基线。 |
| [Inspect AI 0.3.297](https://pypi.org/project/inspect-ai/0.3.297/) MIT · [接口](https://inspect.aisi.org.uk/reference/inspect_ai.html) | 隔离的可选对照实验，评估运行与封存答卷重判。额外依赖与日志扩大可信边界，默认路径不依赖该框架。 | `python -m probes.inspect_bridge`。结果见独立报告。移除专用环境即可。 |
| [cryptography 50.0.0](https://github.com/pyca/cryptography) Apache-2.0 或 BSD-3-Clause · [Ed25519](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/) | 可携带证据包用公钥验证，服务内签名仍由标准库 HMAC 完成。本地临时公钥可检出误改，不能证明发布者身份。 | [签名与重放代码](../dbe/evidence.py)。生产可换为持久签名服务，要求从可信渠道固定公钥并支持轮换。 |
| [PostgreSQL 16.2](https://www.postgresql.org/docs/16/) · [许可](https://www.postgresql.org/about/licence/) | 增加跨进程持久化与行级约束，代价是连接与运维开销。此版本用于一次本地集成试验。 | `python -m checks.pg_integration` 需要非 root 的本地 PostgreSQL 二进制。开发环境可切换 SQLite，部署前应另选已修补版本复测。 |
