# Dynamic Benchmark 控制面 API v1

所有业务路径均以 `/api/v1` 开头。请求与响应使用 UTF-8 JSON。运行后访问 [OpenAPI](http://127.0.0.1:8000/openapi.json) 查看请求模型、参数和状态码。字段约定见 [模块契约](CONTRACT.md)。此处的导出包含私有审查材料，不能交给考生。独立候选 HTTP 服务只有公开信封协议，详见 [运行器](runtime.md)。

## 本地运行一遍

在项目根目录启动服务后执行下列 Python 程序。默认演示允许受信任的本机用户访问。若配置了凭证，请先通过安全渠道在当前终端设置 `DBE_REVIEWER_TOKEN`。示例不会打印令牌或引用原文。

```python
import json, os, time, uuid, urllib.request

base = "http://127.0.0.1:8000/api/v1"

def api(path, data=None, key=None):
    headers = {"Content-Type": "application/json"}
    if token := os.getenv("DBE_REVIEWER_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    if key:
        headers["Idempotency-Key"] = key
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(base + path, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

s = api("/bootstrap")["recipes"][0]
s["id"] = "example-" + uuid.uuid4().hex
spec = {"scenario": s, "strategy": "dynamic", "budget": {"max_calls": 1}}
preview = api("/preview", spec)
assert all(t["validation"]["passed"] for t in preview["tasks"])
release = api("/releases", spec, uuid.uuid4().hex)
job = api("/runs", {"release_id": release["id"], "candidate": "rule"}, uuid.uuid4().hex)
path = "/runs/" + job["id"]
for i in range(200):
    job = api(path)
    if job["status"] not in ("queued", "running"):
        break
    time.sleep(0.2)
assert job["status"] == "completed", job["status"]
assert api(path + "/replay", {}) == api(path + "/export")
print(job["report"]["metrics"])
```

## 调度与预算

`POST /preview` 和 `POST /releases` 的 strategy 支持 static、fixed、dynamic、coverage、reserved。默认 dynamic。reserved 先保留全部固定时点，剩余额度再按时间分配。例如 `{"strategy":"reserved","quota":9,"delay":60}` 与 scenario 一并提交。额度小于固定时点数返回 422。delay 使用模拟秒，quota 限整卷题数，budget 控制每题资源。历史四策略比较保持原有实验设计。见[预算试验](BUDGET.md)。

## 停止处理与副本核对

撤回单张试卷后，评审者仍能按历史版本重判。需要停止处理某个场景时，管理员向 `/scenarios/{id}/stop-processing` 发送 `{"reason":"withdrawn"}`，另可选 expired 或 operator_hold。三个原因均为持久停用，当前没有恢复入口。相同原因重提返回最新处置状态，换原因返回 409。停止令和副本回执各自按业务标识去重。

同一租户、同一场景 ID 下的所有试卷在同一写事务内撤回，排队和运行中作业取消，已提交的旧答卷无法再经控制面读取、导出或重判。停用后新请求返回 404，列表在分页前过滤。已启动的读事务和在途外部调用可能继续完成，必须单独核对。该机制无法识别改名后重新输入的数据，也不能控制数据库管理员、既有导出或其他服务的独立副本。合成配方和静态研究摘要仍可使用。

用响应中的 `scope` 查询处置进度。只有保留期已过并成功执行 DELETE 才会清除 online 待办。backups、candidate、exports 三类副本须分别核实，在 /receipts 提交 target、disposition（deleted 或 not_applicable）及外部证明文件的小写 64 位十六进制 SHA-256。重复相同凭据可重试，覆盖原回执返回 409。审计记录保留原对象标识，禁止在 ID 中使用个人信息。删除后保留租户范围的停用摘要，拒绝同一 ID 再次进入。迁移签名材料时须同步验证历史停止令。

pending 为空仅代表已记录处置声明。返回值 `external_deletion_verified` 始终为 false，外部证据本体和独立核验由数据负责人保管。恢复旧备份前要比对[审计见证](ANCHOR.md)、最新停用清单和在途请求。

## 身份、配额与幂等

- `DBE_TOKENS` 是令牌到身份的 JSON 映射，值为 `{"tenant":"lab","role":"reviewer"}` 等记录。每个令牌最少 16 个 ASCII 字符，建议用密码学随机数生成至少 32 字节。客户端发送 `Authorization: Bearer <token>`。令牌由服务端映射到唯一租户，客户端不能提交租户字段切换权限。
- `viewer` 仅可读取 `/bootstrap` 汇总和受保护的根路径 `/metrics`。查看参考、预览、创建、运行、审查与发布均要求 `reviewer` 或 `admin`。`admin` 还可以执行保留期满后的删除。当前演示未做独立作者、复核员和签发人分权。
- 单机无配置模式只适合可信进程共用的开发机，仅开放回环请求。不要将此模式经代理转发，也不要让未受信任的服务与控制面共享网络。HTTP 考生要求启用令牌、配置 `DBE_SUT_URL` 且该端点通过运行器白名单。
- 控制面 POST 限制 1,000,000 字节，拒绝重复 JSON 键和分块上传。列表参数为 `limit`（1 至 100，默认 50）、`offset`（默认 0）。每个进程按租户限流，默认每分钟 600 次，可调整 `DBE_RPM`。队列每租户至多 64 个待执行或执行中作业。
- 持久化写请求可带 `Idempotency-Key`，最长 128 字符。租户内同键同内容返回原始响应。同键换请求返回 409。轮询作业状态时请查询作业 ID。纯预览、制卷对照和实验每次都会重新计算。停用或删除时只清理对应场景的新版幂等响应。升级前未记录所属场景的旧缓存会在该租户首次停用或删除时一并清理，升级前须排空旧请求和重试。
- 错误响应形如 `{"detail":"record unavailable"}`，跟踪编号在 `X-Request-ID`。401 为凭证无效，403 为拒绝访问，404 为查无记录，409 为状态冲突，413 为超限，422 为输入错误，429 为限流，503 为未通过启动门禁。

## 端点

| 方法与路径 | 请求 | 用途与返回值 |
|---|---|---|
| GET /bootstrap | 无 | 返回身份、overview、recipes、components、candidates、defects、scenarios、releases、runs、audit。评审者另获独立开发实验 study 与 calibration。最新 12 个作业包含报告 |
| GET /gate | 无 | 启动时四臂和短暂变化回归结果。失败时禁止新发布、回滚、调度和自动种子 |
| POST /compose | scenario、components 数组 | 组合额外组件并返回编译后的场景 |
| POST /preview | scenario、EvaluationSpec 各参数 | 生成并验证，返回 Bundle，含 changes、targets、tasks、quality 和 invalidations，不落库 |
| POST /view | scenario、at、可选 valid_at | 审查者查看指定时点考生能看到的 observations 及独立 reference |
| POST /scenarios | Scenario | 整体保存新版本，返回场景。同摘要不重复建版 |
| GET /scenarios | 分页 | 最新场景数组 |
| GET /scenarios/{id} | 可选 revision | 当前或历史场景 |
| GET /scenarios/{id}/versions | 分页 | revision、created_at、digest |
| POST /scenarios/{id}/observations | Observation | 按投递 ID 幂等追加，返回新版本。重复投递用新 id、同 event_id |
| GET /scenarios/{id}/changes | 无 | 重新运行默认检测器 |
| POST /scenarios/{id}/stop-processing | reason | 管理员永久停用场景全部版本，返回处置状态和 scope |
| GET /processing-stops/{scope} | 无 | 管理员查询处理停止令和待处置副本 |
| POST /processing-stops/{scope}/receipts | target、disposition、evidence_sha256 | 管理员登记已核对凭据的摘要 |
| DELETE /scenarios/{id} | 无 | 须先撤回活跃发布并满足保留期限。返回删除审计 |
| POST /releases | 同 /preview | 通过校验后原子保存场景、签名和发布摘要 |
| GET /releases | 分页 | 发布摘要数组 |
| GET /releases/{id} | 无 | 摘要与已校验的私有发行包 |
| GET /releases/{id}/export | 无 | 下载签名发行包 JSON |
| GET /releases/compare | left、right | 题目 ID 增减及共同题目中参考已变更的 ID |
| POST /releases/{id}/revise | scenario | 对照增量失效集合与独立完整重建，返回带 invalidations 和 rebuild_equal 的新草稿 |
| POST /releases/{id}/withdraw | 无 | 撤回并阻止新调用，取消进行中的调度 |
| POST /releases/{id}/rollback | 无 | 恢复与当前场景摘要一致且未撤回的历史版本 |
| POST /reviews | scenario_id、item、decision、reason | decision 取 reject 或 reviewed。拒绝活跃试题会撤回整卷。已阅无法绕过校验 |
| POST /candidates | name、adapter | 为获准实现注册租户内别名。拒绝任意命令或 URL |
| POST /runs | release_id、candidate、可选 mode、only | 入队，mode 取 snapshot、push、pull。only 为单个题目 ID，表示新调用。外部适配器仅支持 snapshot |
| GET /runs | 分页 | 作业数组 |
| GET /runs/{id} | 无 | 作业、进度与终态报告 |
| GET /runs/{id}/checkpoints | 无 | 包括重试前作业产生的已封存记录，按执行代次与题序排列 |
| POST /runs/{id}/cancel | 无 | 取消尚未完成的作业，不保证已发出的外部请求能中止 |
| POST /runs/{id}/replay | 无 | 验证已封存提交、参考、判决和统计，返回重判报告，不调用考生 |
| GET /runs/{id}/export | 无 | 下载完整报告 JSON |
| GET /audit | 分页 | 操作、对象、时间、原因与认证哈希链 |
| GET /audit/verify | 无 | 重新核查当前租户审计链 |
| POST /experiments/acceptance | 无 | 重新运行本地四臂与短暂变化回归。外部服务回执须另行检验 |
| POST /experiments/compare | scenario | 在相同题量上限下比较 static、fixed、dynamic、coverage |

发布状态有 active、superseded、withdrawn。作业状态有 queued、running、completed、failed、cancelled、dead。只有 completed 作业可获取正式报告。系统换版后如签名版本、凭证或处理权不再允许重放，应保留审查记录并冻结下游调用。

## 持久化和恢复

默认 `DBE_DATABASE=.local/dbe.sqlite3`。SQLite 使用 WAL 与外键，写入时使用立即事务。PostgreSQL 使用 `postgresql://` 连接字符串、租户事务级 advisory lock 和一致性读快照。数据库维护者需配置 `DBE_SIGNING_KEY` 及 `DBE_TOKENS`。五次迁移的 SQL 摘要记录在 migrations 表。已应用的 SQL 被改写会阻止启动。Compose 在独立迁移后使用受限应用角色。生产环境仍需核对租户隔离、独立密钥托管和正式迁移窗口。

持久化的场景版本按投递索引，发布内容与摘要同事务保存。保存新场景立即停用旧发布。常规发布不能隐式恢复历史草稿。显式保存是授权编辑操作，真实生产环境还需将处理权接入外部政策服务。按租户派生 HMAC 密钥，签署发布、检查点、报告和审计链。HMAC 校验要求共享密钥，外部审查者不能仅凭发行包确认来源。审计尾部截断仍需外部可信锚点。

`DBE_WORKER=1` 时每个应用进程内运行一个执行线程。租约 120 秒，提交检查点续约。每次调度前检查租约和取消状态，过期代次不得写入。已封存完整报告在单独事务中确认。若完整报告已写入而进程退出，恢复时校验并重判，再确认一次，无需重新调用。独立快照可从已验证前缀续跑。部分外部快照须固定 DBE_SUT_REVISION，未知投递结果进入 dead，不自动重发。推送和拉取需重建会话。详见[恢复规则](RECOVERY.md)。

`DBE_RETENTION_DAYS` 默认为 30，约束主动删除的最低数据年龄，从最新场景版本起算。删除级联移除场景、投递、发布、审查正文、作业和检查点，保留审计链和非敏感对象 ID。不要在 ID 中存放隐私。备份、日志和外部候选的独立副本须另行处置。没有自动定时清理或物理擦除保证。

### SQLite 操作示例

```bash
python -m dbe.ops backup /tmp/dbe.bak
# 停止服务。为一个全新的恢复路径准备原始独立密钥。
# 若使用环境密钥，保留 DBE_SIGNING_KEY，跳过下面的 install。
install -m 600 .local/dbe.sqlite3.key .local/restored.sqlite3.key
DBE_DATABASE=.local/restored.sqlite3 python -m dbe.ops restore /tmp/dbe.bak
DBE_DATABASE=.local/restored.sqlite3 python -m uvicorn dbe.api:app --host 127.0.0.1 --port 8000
```

备份包含数据库和相邻的 `.json` 校验清单，密钥必须另行保存。恢复仅能写到新路径，会核验内容摘要、HMAC、SQLite 完整性、外键、审计、发行包和报告封印。切换服务前应复查就绪探针、租户权限和抽样重判。不要对正在运行的 PostgreSQL 数据目录使用这个命令。

### 复现检查

```bash
python -m pytest -q checks/test_api.py
# 非 root 用户。使用系统 PostgreSQL 的 initdb 和 pg_ctl。
PG_BINDIR="$(pg_config --bindir)" python -m checks.pg_integration
# 同样可使用独立测试库。不要设置为任何已有业务库。
DBE_TEST_POSTGRES=postgresql://localhost/dbe_test python -m pytest -q checks/test_api.py
```

临时集群使用 pgserver 0.1.4 提供的 PostgreSQL 16.2，限本机测试。历史输出见 `evidence/postgres.txt`。本轮脚本运行控制、恢复、双进程、处理许可和见证共 60 项检查，包含部分 SQLite 重复项。[部署说明](DEPLOY.md)与[上线复核](READINESS.md)列出了覆盖范围。生产高可用与跨机切换待验证。
