# Dynamic Benchmark Engine

[MIT](LICENSE) · Python 3.12 · [API](engineering/schemas/openapi.json) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

An event-driven evaluation engine for data and context systems. Replay synthetic observations, generate new tests from meaningful changes, validate independent references and score each claim against its evidence. Includes a Chinese web console and an HTTP example. All published results use synthetic development data.

**Data & Context · 2.0.0rc1+r34 · 受控合成试点 · 未获生产放行**

## R3.4 · 商家规则与用户授权 · 2026-12-18

[服务与接口](engineering/R34_SERVICE.md) · [运维手册](engineering/R34_OPERATIONS.md) · [离线演示](demos/r34/Explorer.html) · [接口、决策与复现](engineering/R34.md) · [合成输入](examples/r34/) · [预期输出](evidence/r34/)

商家改版时逐字段比较旧授权与新需求。旧授权仍覆盖的部分可继续使用。新增用途、扩大的适用范围和敏感字段分别检查。可用字段只供内部组卷。候选包还要通过来源、证据、触发条件和交付前全部时间边界复核。

可直接用浏览器打开解压后的 `demos/r34/Explorer.html`。开发环境运行 `make setup` 和 `make r34-check`。运行 `make r34-serve` 后打开 [R3.4 工作台](http://127.0.0.1:8034/r34)。命令行入口为 `python -m dbe.r34`。本版有独立服务、模拟队列和持久化存储，既有 R3.3 默认入口保持原行为。

## R3.3 · 动态场景工作台 · 2026-12-15

**[打开系统体验](https://totem-context-r33.ct3471.chatgpt.site/)**　·　[直接比较组合选卷](https://totem-context-r33.ct3471.chatgpt.site/?page=lab)　·　[用户视图示例](https://totem-context-r33.ct3471.chatgpt.site/user.html?view=fitness.update.1.0)　·　[网页源码与复现](demos/r33/)

在「健身」中将 45 分钟改为 20 分钟，再点「目标切换」和「复核前撤权」。前者只更新时长，改变任务目的会重组试卷，撤权会阻止交付。点「用户视图」可单独查看服务结果。公开站回放 120 组场景条件与 240 组组合选择实验，保留 R3.1 的独立演示入口。

本分支包含 R3.1 至 R3.3 的合成研究实现。可在本地运行出卷、独立验卷、候选包评分、授权复核与场景回放。网页只展示预先计算的合成案例，不接受真实授权、不接入外部平台、不触发真实服务。演示中的视图分离不提供生产权限控制。

[开放文本配对结果](evidence/r33/paired.json) · [未确认入口](evidence/r33/closed.json) · [恢复与补扫](evidence/r33/clock.json)

[总体架构与试验边界](engineering/R33.md) · [触发与补扫](engineering/R33_CLOCK.md) · [选卷算法](engineering/R33_PORTFOLIO.md) · [商户确认](engineering/R33_CONFIRMATION.md) · [最后一批独立措辞](engineering/R33_HORIZON.md)

建议只在隔离环境进行可信宿主、显式确认的结构化联调。正式入口未连接真实流量。默认动态单卷。组合选卷与开放文本模拟只用于研究。保留初测和后续回归记录，最后 70 条合成指令严格通过 46 条，仍有 2 条禁项进入内部预览。

使用 Python 3.12 在本目录中执行 `make setup` 和 `make r33-check`。跨版本复算只适用于另存的原始研究归档，需要相邻的 R31、R32 和 evidence33 目录，方可运行 `make r33-verify r33-language`。通过 `make r33-lab` 生成本地交互回放。R3.2 的固定摘要复算须在交付包的 R32 目录下进行。

### R3.2 · 历史合成联调 · 2026-12-15

[先读当前架构和复算指南](engineering/R32.md) · [第一轮复核](engineering/R32_C2.md) · [配对试验](engineering/R32_F.md) · [商家接入](engineering/R32_MERCHANT.md) · [人工双标](engineering/R32_HUMAN.md)

本包保留原版协议，新增独立出卷、可恢复的离线触发扫描、独立进程候选接口、短暂更正与撤权拦截、商家宿主接口和逐题复算工具。只允许合成联调，真实出站未开放。先在此目录运行 `make setup`，然后 `make pilot-preview` 或 `make r32-showcase`。`make r32-boundary` 可检查商家独立审批、用户确认和撤权。另见 [新语句复核](engineering/R32_EXIT.md) 与 [修订前失误](engineering/R32_CHALLENGE.md)。此处描述 R3.2 归档时的运行方式。

### R3.1 · 历史联调说明

[架构、三端体验、测试命令与回退](engineering/CONTEXT_R3.md) · [接口与样例](engineering/r3/contracts.json) · [验卷规则](engineering/R3_C2.md) · [试验说明](probes/context_eval_next/README.md)

首次安装执行 `make setup`。只预览用 `make pilot-preview`。本地模拟接收用 `make pilot-demo`，打开 [本机入口](http://127.0.0.1:8765/)，依次体验内部评审、商家运营、商家审批和移动端。所有账户及数据均为合成样例。真实发送未启用。当前沿用原包版本，R3.1 表示新增接口契约版本。

原工作台仍由 `make demo` 单独运行。两套路径使用不同的启动入口与数据范围。

独立的命题与评测平台。可用合成观测创建试卷，跟踪证据和授权，调用独立 HTTP 考生，逐字段判分并离线重判。无需 Totem 凭据、模型密钥或外部数据库。当前覆盖有限语法和十个合成场景族，未获生产放行。

[上线复核与阻塞项](engineering/READINESS.md) · [原版交付报告](engineering/Dynamic_Benchmark_Engineering_Report.pdf) · [需求及证据矩阵](engineering/TRACEABILITY.md) · [交互指南](engineering/ui.md) · [架构](engineering/ARCHITECTURE.md) · [API](engineering/API.md) · [独立复核](engineering/REVIEW.md) · [部署与安全](engineering/OPERATIONS.md)

## 内部评审分支 · Context 选卷

新增 [两轮选卷、交付复核与反馈说明](engineering/CONTEXT_SHADOW.md)。运行 `make setup` 和 `make demo` 后打开 [本地工作台](http://127.0.0.1:8000/#context)。运行 `make context-replay` 生成单文件合成回放，`make context-check` 复核选卷与最终输出。仅供内部影子评估，不会自动替换 Totem 的排序或向用户发送内容。新增 responsive 调度是显式可选策略，默认不变。已登记语义模板以外的自由题干不再自动获准，请先检查 [接口变更](engineering/CONTEXT_SHADOW.md)。

## 2026-12-14 更新

- **评测质量**　新增 `reserved`，先保留固定检查点，再把剩余额度分给变化题。七问同调用量下，组合命中从 99/260 升至 112/260，估算 Token 增加 9.4%，动态目标评分从 96/108 降至 40/108。固定加问 09:15 同样命中 112 个组合。保留原有默认策略，参见[预算和窗口对照](engineering/BUDGET.md)。
- **版本验收**　[HTTP 试验与两版对比](engineering/FIELD_TRIAL.md)按题列出改善、退化、持续失败与授权违规。十族 86 题重复三次，共 258 份示例回执。[离线双人标注及仲裁](engineering/REVIEW_PROTOCOL.md)可交接 91 个快照与 138 个字段，真实盲审尚未进行。
- **运行保障**　新增[断点恢复](engineering/RECOVERY.md)、[场景停用与副本核对](engineering/API.md#停止处理与副本核对)、[审计见证](engineering/ANCHOR.md)、[独立执行器与容器恢复](engineering/DEPLOY.md)。[单机三租户负载](evidence/soak-postgres.json)完成 1,430 个作业，无错误。尚未验证跨主机切换或长期容量。

已有数据库需先停接单、排空旧执行器、核对备份，再升级迁移 004 与 005。Compose 新增独立应用数据库账号。见[运维流程](engineering/OPERATIONS.md)。原合成证据和 `dbe/2.0.0rc1` 协议标识保留，部署请同时记录 Git 提交和构建制品摘要。

## 快速启动 · Quick start

验证环境为 Linux x86-64、Python 3.12.16、venv、GNU Make。首次安装需能访问 Python 包源。

```bash
git clone --branch release/r3.3 https://github.com/Chenxiao-Tian/dynamic-benchmark-engine.git
cd dynamic-benchmark-engine
make setup
make demo
```

打开 [中文工作台](http://127.0.0.1:8000/) 和 [接口说明](http://127.0.0.1:8000/docs)。另有[离线 OpenAPI](engineering/schemas/openapi.json)和[领域模型](engineering/schemas/schemas.json)。端口占用时用 `make demo PORT=8080`。按 Ctrl+C 停止服务。第一次启动会在 .local 下创建 SQLite 和密钥，签发合成聚餐试卷，运行内置考生。空库演示可用 `DBE_SEED=0 DBE_DATABASE=.local/empty.sqlite3 make demo`。不需前端构建或 Node 服务。

**仅供受信任的本机使用。** 默认免登录模式只接受回环访问，请勿设公网转发或上传敏感内容。共享环境需启用鉴权，参阅[环境变量示例](.env.example)。不要把审查包发给被测系统，不要用本地进程运行不受信任的脚本。

![由本地新库签发的聚餐试卷](evidence/screens/overview.png)

## 五分钟核验

1. 打开「实验室」运行四臂实验。真实更正组新增一道题，移除、替换为重复、切断命题信号三组均新增零题。切断信号组仍有一个独立目标，覆盖为 0/1，后三题的参考地点仍为 C。
2. 查看短暂变化。09:22 地点 B 变 C，09:24 恢复 B。忽略局部更正的考生在固定卷通过 6/6，增补卷通过 6/7。09:23 应答 C 并引用 e3，实际答 B 且引用 e2。
3. 在「场景工坊」另建场景，修改原文、来源、收件人或有效时间。「环境时间线」分别检查可见材料和参考。「动态命题」查看命题原因、依赖、校验和失效。
4. 在「评测控制台」选择系统，启动评测，查看逐字段错误、重判或单题重跑。在「基准质量」追踪缺口，在「发布与审计」比较版本、检查回执并导出。重判读取历史答卷，重跑会重新调用。

## 复现与证据

下列命令在项目根目录运行。新采集写入 .local 的独立目录，原始交付记录在 evidence。归档校验不调用考生。签名、随机调用号、时间和性能观测会因运行而异。

| 命令 | 结果 |
|---|---|
| `make acceptance` | 重新运行四臂和短暂更正，启动临时回环 HTTP 服务。原记录见 [acceptance.json](evidence/e01/acceptance.json) 和 [服务回执](evidence/e01/service.json) |
| `make replay` | 验签、重建、重判 25 条调用，并运行独立结构检查器。该检查器单独使用时不验证身份 |
| `make report` | 输出随包的 [回归](evidence/e01/) 和 [策略及考生结果](evidence/study/comparison.json) |
| `make benchmark` | 按[预登记方案](engineering/preregistration.json)重新运行十族四种子、四种策略和完整卷。查看[故障见证](evidence/study/witnesses.json)及[逐流指标](evidence/study/streams.json) |
| `make archive-audit` | 逐条重建公开输入并重判 200 份试卷记录、4,480 次运行和 21,896 次尝试。[离线审计](evidence/archive-audit.txt) |
| `.venv/bin/python -m checks.oracle_audit` | 在隔离解释器中复核 [75 个开发向量](evidence/oracle-audit.json)、88 个合法及 402 个错误答案 |
| `.venv/bin/python -m probes.load_local --output "$(mktemp -d)/load.json"` | [短时本机负载](engineering/load.md)，四个客户端，预览与作业各 20 次 |
| `make lint test` | Ruff、mypy 和非浏览器检查 |
| `make legacy-test` | 原交付分支 365 项 Python 回归、Context Lab 19 项 Node 回归和内存干预试验 |
| `make integration-test` | 9 项 Chromium 交互及 60 项含临时 PostgreSQL 的检查。部分用例与常规套件重叠 |
| `make verify` | 依次运行上述静态检查、主套件、历史及集成检查、验收、回放、原四策略实验和新旧归档逐条对照。见[原版控制台记录](evidence/verify.txt) |
| `make schema-check field-test` | 比对生成的 API 和数据模型，重新采集并离线核对十族 HTTP 快照 |
| `make budget-test` | 重跑 13 组预算与 6 组延迟试验，重判并对照两份稳定汇总 |
| `make restore-drill upgrade-test` | 临时双后端恢复与原版非空库升级，需要包含原始提交的完整 Git 历史 |
| `make soak-test SOAK_SECONDS=180` | 临时 PostgreSQL、三个租户、两个独立执行器、六个并行客户端 |
| `make deploy-test` | Docker Compose 启动、实际入队执行、备份恢复到新库、重建并重判 |
| `make schemas` 与 `make preview` | 重新导出模式与[实机截图](evidence/screens/)，会更新工作目录中的对应制品 |

`make benchmark` 在临时目录的 `study` 子目录保存新研究。若要验证新采集，使用 `.venv/bin/python -m dbe replay --out .local/acceptance-实际目录名` 和 `.venv/bin/python -m dbe.archive .local/benchmark-实际目录名/study`。Inspect AI 的独立虚拟环境和运行命令见[复核报告](engineering/REVIEW.md)，ARE 时钟和 EnvScaler 初值探针见[框架试验](engineering/frameworks.md)。它们均不在默认运行路径内。

### 完整测试前置条件

另备 Node.js（本次 24.x）、Chromium、PostgreSQL 二进制。请以非 root 用户运行数据库测试。以下两组选项选其一。

```bash
# 在系统已具备浏览器动态库时，可在虚拟环境下载测试浏览器和临时数据库工具
.venv/bin/python -m playwright install chromium --only-shell
.venv/bin/python -m pip install pgserver==0.1.4
make verify
```

```bash
# 或指向已安装的 Chromium 和含 initdb、postgres、pg_ctl 的目录
DBE_CHROMIUM="$(command -v chromium)" PG_BINDIR="$(pg_config --bindir)" make verify
```

需要 Playwright 系统依赖时可在允许安装系统包的测试机使用 `.venv/bin/python -m playwright install --with-deps chromium`。仅启动工作台不需要以上测试组件。[原版主套件日志](evidence/pytest.txt)记录 252 项通过和一条 Starlette 测试客户端依赖弃用警告。[PostgreSQL 记录](evidence/postgres.txt)单列，不重复累加。

## 读懂实验

| 策略 | 调用 | 检出故障种类 | 场景族与故障组合命中 |
|---|---:|---:|---:|
| 静态末次快照 | 1,080 | 21/26 | 94/260 |
| 固定时点 | 6,480 | 26/26 | 110/260 |
| 变化驱动 | 6,480 | 24/26 | 95/260 |
| 覆盖优先 | 6,480 | 24/26 | 97/260 |

每个场景和考生最多六问，静态快照仅问一次。只有规则对照通过、单一故障改变答卷并导致判错时才计命中。按十个场景族重采样，变化驱动相对固定时点的组合命中率差为 −5.77 个百分点，95% 区间为 −8.08 至 −2.69。早期提问挤占了迟到和重复投递的检查机会。静态与变化驱动均检出 19 类，分别独有 2 类和 5 类。各策略的规则对照均无误拒。样本是公开合成开发集，未以盲测检验优越性。人类复核成本未测量。

完整卷另行取消六问上限。148 个正变化、152 个负控，程序参考下检出 148 个且误报 0 个。40 个正变化与固定时点重合，剩余 108 个动态目标中 104 个完成评分，4 个到提问时已经再次变化。规则、最后到达、关键词、忽略局部更正分别通过 344、196、108、228 题，分母均为 344。全部由合成适配器实际作答。开发向量由独立测试路径按配方编写，未经人类盲审。

## 代码和版本

- [dbe](dbe/) 包括场景编译、原文检测、命题、独立参考、验证、签发、执行、判分、统计、存储与工作线程。[部署](engineering/OPERATIONS.md)包含权限、租户边界、备份、恢复、回退与事故处置。[数据库迁移](dbe/migrations/)在启动时校验。
- [独立考生](examples/sut/) 不导入私有引擎。[运行协议](engineering/runtime.md)说明 HTTP、进程、快照、推送和受控拉取的差别。[场景](engineering/scenarios.md)、[Oracle](engineering/oracle.md)及[协议](engineering/CONTRACT.md)定义扩展入口。执行、回复和业务结果只做独立登记，不组成总分。
- [前端](web/) 为同源原生模块。[检查](checks/) 覆盖属性、反事实、隔离标记、恢复、接口和浏览器。[技术取舍](engineering/DECISIONS.md)标明实际运行范围和未接入部分。
- 保留此前 [Python 引擎](https://github.com/Chenxiao-Tian/totem-benchmark/tree/21a0ced45eb19a5bed2b496a7aa6546c9e5fbe88) 的兼容 CLI、测试、冻结样例与 [Context Lab 回归用例](demos/context-lab/)。原始材料和旧报告见上游。当前工作台与评测路径使用 dbe/2.0.0rc1。
- 初次检出后可执行 `sha256sum --check --quiet SHA256SUMS` 校验发布时的文件内容。清单不包含它自身。

## 放行判断和后续工作

G0–G4 在受限合成范围通过。G5 已通过单机容器、恢复、故障注入与短时并发检查，跨主机灾备、目标环境隔离和长期负载仍待核验。G6 缺少授权外部系统、独立场景族、可信来源和真人盲审。G7 缺少目标部署、运营目标、责任人及上线批准。完整证据、使用建议和后续验收见[上线复核](engineering/READINESS.md)及[需求矩阵](engineering/TRACEABILITY.md)。

## License

[MIT License](LICENSE) · Copyright © 2026 Chenxiao Tian. Third-party dependencies retain their respective licenses. See the [component decisions](engineering/DECISIONS.md) for attribution and integration scope.
