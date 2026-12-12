# Dynamic Benchmark Engine

[MIT](LICENSE) · Python 3.12 · [API](engineering/schemas/openapi.json) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

An event-driven evaluation engine for data and context systems. Replay synthetic observations, generate new tests from meaningful changes, validate independent references and score each claim against its evidence. Includes a Chinese web console and an HTTP example. All published results use synthetic development data.

**Data & Context · 2.0.0rc1 · 本地工程演示**

独立的命题与评测平台。可用合成观测创建试卷，跟踪证据和授权，调用独立 HTTP 考生，逐字段判分并离线重判。无需 Totem 凭据、模型密钥或外部数据库。当前覆盖有限语法和十个合成场景族，未获生产放行。

[交付报告](engineering/Dynamic_Benchmark_Engineering_Report.pdf) · [需求及证据矩阵](engineering/TRACEABILITY.md) · [交互指南](engineering/ui.md) · [架构](engineering/ARCHITECTURE.md) · [API](engineering/API.md) · [独立复核](engineering/REVIEW.md) · [部署与安全](engineering/OPERATIONS.md)

## 快速启动 · Quick start

验证环境为 Linux x86-64、Python 3.12.16、venv、GNU Make。首次安装需能访问 Python 包源。

```bash
git clone https://github.com/Chenxiao-Tian/dynamic-benchmark-engine.git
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
| `make lint test` | Ruff、mypy 和 245 项非浏览器检查 |
| `make legacy-test` | 原交付分支 365 项 Python 回归、Context Lab 19 项 Node 回归和内存干预试验 |
| `make integration-test` | 7 项 Chromium 交互和临时 PostgreSQL 16 项测试。部分数据库用例与常规套件重叠 |
| `make verify` | 依次运行上述静态检查、主套件、历史及集成检查、验收、回放、预算实验和归档审计。见[控制台记录](evidence/verify.txt) |
| `make schemas` 与 `make preview` | 重新导出模式与[实机截图](evidence/screens/)，会更新工作目录中的对应制品 |

若要验证新采集，使用 `.venv/bin/python -m dbe replay --out .local/acceptance-实际目录名` 和 `.venv/bin/python -m dbe.archive .local/benchmark-实际目录名`。Inspect AI 的独立虚拟环境和运行命令见[复核报告](engineering/REVIEW.md)，ARE 时钟和 EnvScaler 初值探针见[框架试验](engineering/frameworks.md)。它们均不在默认运行路径内。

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

需要 Playwright 系统依赖时可在允许安装系统包的测试机使用 `.venv/bin/python -m playwright install --with-deps chromium`。仅启动工作台不需要以上测试组件。[主套件日志](evidence/pytest.txt)记录 252 项通过和一条 Starlette 测试客户端依赖弃用警告。[PostgreSQL 记录](evidence/postgres.txt)单列，不重复累加。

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

G0–G4 在受限的本地合成范围通过。G5 部分完成，G6 和 G7 需要外部条件。具体证据和缺口见[逐项矩阵](engineering/TRACEABILITY.md)。

1. 保留固定回归时段，为动态检查分配独立预算，在新场景族上预登记并盲测。扩展自由文本输入、独立双人标注和差异仲裁。
2. 以获授权的外部系统复验来源身份、延迟、撤权、历史副本删除和审计链锚定。实测人工复核耗时及真实计费。
3. 验证容器部署、默认禁网的独立执行环境、密钥托管、跨主机恢复和长时容量。完成目标环境安全审计、服务目标、运维责任与上线审批。

## License

[MIT License](LICENSE) · Copyright © 2026 Chenxiao Tian. Third-party dependencies retain their respective licenses. See the [component decisions](engineering/DECISIONS.md) for attribution and integration scope.
