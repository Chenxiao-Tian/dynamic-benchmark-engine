# R3.4 商家联调工作台

工作台通过本地 HTTP 服务操作真实数据库。示例数据与队列都是模拟用途。服务没有向商家、消费者或支付平台发送信息的功能。R3.3 原服务可独立运行，两者不共用任务、令牌和数据库。

## 本地启动

```bash
make setup
make r34-check
make r34-serve
```

打开 [工作台](http://127.0.0.1:8034/r34)。默认只监听本机回环。选“展馆团体参观”，新建订单、提交候选、推进事件。此时商家将留电话门槛下调，原候选失效，其他可用字段保留。继续到用户同意新版，再提交候选并复核。刷新浏览器可以通过 URL 片段中的订单标识重新读取当前状态。历史记录只保留动作、时间和修订号，避免回显已撤回的值。

无账号配置时本机只提供演示评审能力，默认数据库为 `.local/r34.sqlite3`，相邻的 `.key` 文件需保密。原生订单输入、账号模式和专用 PostgreSQL 的配置见[运维手册](R34_OPERATIONS.md)。账号模式需要独立的 `R34_SIGNING_KEY`。前端仅在内存保留本页令牌。生产环境不可直接沿用本地演示模式。

## 路由

以下路径省略 `/api/r34`。完整结构见 [OpenAPI](r34.openapi.json)。管理请求使用 Authorization Bearer。每项写请求要有 8–128 个可打印 ASCII 字符的 Idempotency-Key 和 application/json 内容。相同订单、相同请求和相同键的重试只重放无值回执。相同键被用于不同请求返回 409。建单成功后应持久保存订单 ID，使用 GET 获取最新版本。回执记录的是该请求成功时的版本。

| 方法与路径 | 权限 | 用途 |
|---|---|---|
| GET /examples | reviewer、admin | 合成案例列表 |
| POST /demo/{case_id} | reviewer、admin | 输入空对象，创建独立演示实例 |
| GET /orders/{order} | reviewer、admin | 当前授权、可用字段、需追问的信息、计划 ID、队列状态和最近 50 次动作 |
| POST /orders/{order}/next | reviewer、admin | 演示订单按 revision 推进一格 |
| POST /orders/{order}/queue-demo | reviewer、admin | 演示中将手写候选提交到实际判分路径 |
| POST /orders | admin | 从已批准的初始目录和有权提交的可见前缀创建原生评测订单 |
| POST /orders/{order}/advance | admin | 用 revision、at、updates 以及需要时的 consent_digests 推进时钟与事件 |
| POST /policies/publish | admin | 对当前租户同一商家和用途下的全部活动原生订单原子发版 |
| POST /orders/{order}/queue | reviewer、admin | 复核 revision、plan_id 及候选列表，仅将通过校验的优胜候选存入加密队列 |
| POST /orders/{order}/verify | reviewer、admin | 复核当前候选，记录模拟成功并从队列中移除候选值 |
| POST /orders/{order}/close | 原生仅 admin，演示允许 reviewer | 关闭订单，替换活动状态，离开商家活动组，不复用该任务 ID |
| GET /schema | admin | 获取当前服务的 OpenAPI 定义 |

`/healthz` 和 `/readyz` 路径无前缀。后者读三张表。`/metrics` 返回调用方租户在当前进程的状态码计数及停用的出站标志。在账号模式下 viewer 仅能读指标。401 表示需认证，403 表示无权限，404 表示不可用，409 表示版本、队列或重放冲突，422 表示结构不合法，429 表示租户达到本进程限额。客户端不要以旧缓存替代失败的复核。

## 商家发布与授权

每个活动组由租户、商家及用途共同确定，最多 32 笔活动原生订单。演示实例相互独立。原生建单必须使用当前目录，不能把发布事件写入普通增量。字段字典预先登记，最多 8 项。发版可在字典内新增索取项、改变条件或禁用字段，同名版本内容不可变。业务方批准之后，由可信管理员一次提交 `recipient`、`purpose`、`base`、`version`、完整 `definition`、`at` 和全体 `revisions` 映射。缺单、过时、晚于发版的订单时钟或任一写入失败都会回滚整组。成功回执的 revision 属于活动组，每个订单须独立 GET。对不再有效的候选记录失效原因，仍然有效的队列可继续复核。提交版本、披露页面与真实审批身份由宿主负责。

原生订单按显式评测时钟运行。每次 advance 的 at 必须严格递增，增量可见时间必须在上次时刻之后且不晚于 at。无事件时用空 updates 推进。仅凭 verify 不会读取真实世界变化或自动前推模拟时钟。宿主须先同步增量和时钟，再提交复核。单次同步包含撤回和恢复时也会检查中间边界。跨实体来源、逐字段授权及保守拒绝条件见 [R34.md](R34.md)。

## 持久化和验证

独立安装 `r34_heads`、`r34_log` 和 `r34_keys`。SQLite 写事务与 PostgreSQL 租户事务锁保证原子提交，写入另行核对修订号。按租户和订单派生密钥，使用 AES-GCM 保护状态和无值回执。审计链验证读取范围内的连续性和完整性，无法识别整库回退。关闭订单不会擦除数据库旧页、历史备份或访问元数据。角色隔离以租户为单位，未实现按订单分派不同 reviewer。

```bash
make r34-storage
.venv/bin/python -m probes.r34_drill
```

第二条命令新建临时目录和合成账号，启动本机服务，8 个线程并行推进 24 笔订单，检查冲突、重复键、撤回、恢复、在线备份和服务重启。结果中的写入延迟含本机 HTTP 开销，仅用于这次演练。要复测 PostgreSQL，请使用全新、可丢弃的独立测试库，将连接设置为 `DBE_TEST_POSTGRES`，另设 `DBE_DISPOSABLE_POSTGRES=1`，执行 `make r34-storage` 及 `.venv/bin/python -m probes.r34_drill --disposable-postgres`。不要指向业务数据库。PostgreSQL 分支测试服务重启及库内持久化，不执行异地备份恢复。

## 浏览器与独立恢复演练

在源码根目录执行以下命令。浏览器用例使用真实 Uvicorn 服务与临时 SQLite 文件，覆盖四个案例、三个屏幕宽度、刷新、重新认证和两个标签页同时处理同一订单。已有 Chromium 时可设置 `DBE_CHROMIUM` 指向它并跳过安装浏览器。

```bash
.venv/bin/python -m playwright install chromium
make r34-browser
```

PostgreSQL 的独立恢复测试使用本机的两套临时集群。使用非 root 用户，需安装 PostgreSQL 服务端和同版命令行工具，或用 `PG_BINDIR` 指定包含 initdb、pg_ctl、createdb、pg_dump 和 pg_restore 等程序的目录。此命令只调用它自己创建的回环数据库，不需要现有 DSN。

```bash
make r34-pg-restore
```

本次使用 PostgreSQL 16.2，第一套临时集群内写入 24 笔合成订单并用 pg_dump 导出，原服务停止后，用 pg_restore 在另一套集群恢复。核对 24 份订单视图和 24 份幂等回执。8 个排队候选可正常复核，8 个发版后失效的候选和 8 个已复核的候选均拒绝再次复核。演练期间没有向来源追加新事件。该试验未覆盖异地恢复、备份之后的日志追赶或真实用户撤回授权的同步。

## 商用放行条件

当前验收仅覆盖合成场景和隔离服务。上线前需确认真实身份、审批与用户同意的可信来源，建立可靠的时间推进和事件采集机制，单独审核真实出站、数据留存与销毁。仍需在部署目标上验证容器启动、外部密钥管理、容灾、独立审计锚点、真实负载、产品与隐私规则。审批未完成前不要连接真实账号、个人信息和商家出站接口。
