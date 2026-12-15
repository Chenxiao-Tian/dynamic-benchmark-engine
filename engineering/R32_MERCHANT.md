# R3.2 商家接入和合成试跑

**可交给商家平台团队进行隔离联调。** 入口默认关闭。宿主负责认证并逐请求确认授权，子应用核对受众、租户、场景、人员、角色和时间。商家只能配置合成策略与比较同场景试跑。此入口没有真实任务输入、考卷、候选包、消费者服务、外发或角色切换接口。R3.1 的 `make pilot-demo` 保留原演示角色，不能作为本接入方式的认证服务。

## 本地复算

从项目根目录运行。探针用进程内 ASGI 客户端，首次命令创建并清理临时库。时间观测会浮动，不能用来估算商家服务时延。

```bash
.venv/bin/python -m probes.merchant_host
.venv/bin/python -m pytest -q checks/test_r32_merchant_host.py checks/test_merchant_portal.py
DBE_R3_PG=1 .venv/bin/python -m pytest -q checks/test_r32_merchant_host.py
```

最后一项需要非 root 用户和 PostgreSQL 二进制，可使用项目既有的 pgserver 测试依赖。它启动一次性回环数据库。新入口的 13 个用例分别在 SQLite 和临时 PostgreSQL 通过。8 个原商家回归在 SQLite 通过。两种后端重复使用同一套用例。测试客户端有 Starlette 对 httpx 的弃用提示，见项目锁定版本。

双租户探针使用相同草稿键和试跑键。北区与南区各保留一份试跑记录，每份含 12 个基准位置和 12 个候选位置。两侧健身示例的每组均有 3 个完整预览、0 个缺项、4 个拒选、4 个拦截、1 个未触发。每组 12 个业务结果全部未评。用例包含主动撤权和重复输入，完整预览占比无法直接解释为准确率。两租户待发记录均为 0。北区独立审批后可读配置，南区维持待审批。五个场景另有分开的投影测试。

## 挂载契约

宿主显式创建 `MerchantStore`，单独指定合成数据库。应与演示登录、实际商家和正式任务完全隔离。启动前按数据库运维流程完成迁移。一个进程内的最小挂载方式如下。

```python
from fastapi import FastAPI
from dbe.merchant_host import MerchantStore, create_merchant_app

db = MerchantStore(".local/merchant-shadow/r32.sqlite")
db.migrate()
host = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
host.mount("/sandbox", create_merchant_app(db, origin="https://merchant.invalid"))
```

这段挂载单独运行时无法登录，访问受控接口返回 401。正式宿主替换示例域名，并在上游认证和授权通过后，向当前请求的 ASGI scope 增加 `GRANT_SCOPE` 键，值为强类型、只读的 `MerchantGrant` 对象。使用宿主已验证的稳定人员 ID，切换岗位或改名后仍应能识别同一人。接入形态可参考 `probes/merchant_host.py` 中的进程内桩，仅用于联调。

| 字段 | 来源和约束 |
|---|---|
| audience | 固定为 `dbe.merchant.synthetic` |
| tenant、actor | 宿主查证的租户 ID 和人员 ID，不接受浏览器自报 |
| role | `operator` 或 `approver`，单次请求只能有一种角色 |
| scenes | 获准场景组成的非空元组，限 breakfast、ride、fitness、shopping、meeting |
| not_before、expires_at | Unix 秒，左闭右开。入口及事务提交前检查有效期 |

宿主每次请求都要确认人员是否仍然属于该租户、当前角色和场景。不要从客户端字段构造授权对象。子应用拒绝查询参数、常见自报身份头及请求体额外字段。写入必须同源，携带唯一的 Origin 和 Content-Length，JSON 上限 4096 字节。响应带 `Cache-Control: no-store` 和 `X-DBE-Mode: synthetic-only`。错误响应仅有固定文案，不回传原输入、凭证或异常栈。宿主另行处理请求体传输限制、超时、速率、异常监控和访问拒绝日志。

## 运营与审批

下表的公共路径为 `/sandbox/api/r3/merchant/{scene}`。沿用 R3.1 合成商家接口，并增加按版本核验的只读接口。

| 方式和后缀 | 身份 | 输入和结果 |
|---|---|---|
| GET 根路径 | 运营、审批 | 本租户配置、场景词表、历史试跑与脱敏汇总。样本数 1 至 4 隐藏，0 单列。场景名称为固定目录 |
| POST /draft | 运营 | token、purpose、allowed。保存新草稿，重复提交同内容不重复创建 |
| POST /trial | 运营 | version、token。对同一批固定场景运行两种配置，重复试跑读取原报告 |
| POST /request | 运营 | version。只有基准未改变、试跑完成且核验一致才进入待审批 |
| POST /approve | 审批 | version。创建人与申请人均不得自批。批准仅在合成库生效 |
| GET /approved/{version} | 运营、审批 | 仅返回核验通过的当前版本、场景、用途、字段上限和 synthetic_only 标记 |
| POST /rollback | 运营 | version、token。按已批准的历史配置新建草稿，仍须试跑、申请和独立审批 |

读取已核验配置只使用 `/approved/{version}`。面板中的 active 表示库中记录的历史状态，default 仅作试跑基准。草稿、待审、已替换、未绑定当前执行版本的试跑和其他租户的版本均不能通过该核验。发生 409 后先刷新当前版本。切换执行版本或更改字段上限时，应使用新草稿键重新试跑。审批不能代替任务授权，回滚不恢复已撤销的权限。

## 证据、限制与回退

- 试跑从 running 变为 completed 时，在同一事务内将租户、场景、两版配置、版本、试跑标识、聚合报告和启动时的引擎文件摘要绑定。后续重读不重签。摘要涵盖 `dbe/*.py`、`dbe/data/*.json` 和 `dbe/migrations/*.sql`，不覆盖宿主、系统镜像与第三方依赖。运行时应使用不可变构建。升级后重新出具证据。
- 申请、审批与按版本读取都会核对试跑证据，并核对每组分母、状态总数、完整和缺项之和、未评数量及耗时。审批不能将合成报告转换成真实商业效果证明。
- 租户审计与控制面写操作同事务提交。审计使用租户内人员摘要，申请和审批带版本。审计写入失败则回滚，返回 503。幂等请求仍可能产生多条审计事件，试跑数量按持久化记录计算。
- 尚未验证真实商家身份服务、权限同步、企业 VI、正式数据库角色和容量。小样本隐藏只是一项展示规则。上线前另需对匿名汇总的推断风险、正式审计留存、密钥轮换、服务可用性和实际流量进行专项验收。本次没有接触客户数据或真实发送接口。
- 停用时从宿主卸载该子应用，保留独立库及审计记录。该改动没有新增迁移，也没有修改原控制台和应用路由。恢复服务前重复执行双租户探针并重新核验有效版本。

## 接到内部考官

新增 `probes/r32_approved_path.py` 示范读取当前批准的版本，并把真实的宿主接口响应交给 `dbe.confirmed_shadow.assess`。测例的宿主身份与用户确认仍为合成，第二位审批人为独立的模拟身份。商家操作台不会得到试卷、候选包或服务字段。切换策略和用户撤回确认的结果见 [受限入口时序](R32.md)。
