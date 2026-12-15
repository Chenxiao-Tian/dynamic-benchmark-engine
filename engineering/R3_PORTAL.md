# R3.1 商家后台联调

基于 440f36b，合成租户、隔离数据库和本地接收方。入口由本地模拟宿主提供。

```python
from dbe.merchant_portal import merchant_router
app.include_router(merchant_router(store, identity, simulate))
```

宿主完成数据库迁移、同源校验、身份校验和统一错误脱敏。identity(request) 返回可信 (tenant, actor, role)。simulate(tenant, demo, policy) 仅在隔离内存运行，policy 为 {scene,version,purpose,allowed}，返回 {status,missing}。不向执行队列写入。页面 /merchant 引用 /assets/merchant.js、/assets/merchant.css、/assets/mark.svg。入口 / 切换合成身份。

| /api/r3/merchant 下的路径 | 入参 | 身份及效果 |
|---|---|---|
| GET /{scene} | 无 | operator、approver 读取当前租户的场景配置、版本及汇总 |
| POST /{scene}/draft | token、purpose、allowed | operator 新建草稿 |
| POST /{scene}/rollback | token、version | operator 从历史版本复制草稿 |
| POST /{scene}/trial | token、version | operator 对同一组合成情形比较当前生效版本与草稿，返回聚合指标 |
| POST /{scene}/request | version | operator 在对照完成后申请变更 |
| POST /{scene}/approve | version | 独立 approver 审批本地策略 |

例：POST /api/r3/merchant/fitness/draft 提交以下 JSON，随后将返回的 version 传给其余操作。试跑在网络重试时复用同一个 token。

```json
{"token":"example-01","purpose":"workout","allowed":["place","minutes","equipment","format"]}
```

## 角色边界

| 角色 | 可见字段 | 可执行操作 |
|---|---|---|
| 商家运营 | 自己的租户名、场景、字段标签、允许用途、版本、试跑对照、生效汇总 | 保存新草稿，隔离试跑，申请变更或回滚 |
| 发布审批 | 同租户的配置、对照、申请状态和汇总 | 只能批准已申请且已试跑的版本，不可由创建人或申请人兼任 |
| 内部评审 | 独立工作台的事件、考题、参考、候选、复核依据及裁剪差异 | 本入口禁止访问 |
| 业务接收方 | 本次任务路由和获准的最小字段投影 | 在本地执行、登记回执，不能访问商家接口 |
| 消费者 | 移动端本次请求、服务回复及必要的状态或澄清 | 提交合成请求，结果不明时使用原请求号重查 |
| 只读访客 | 无商家接口访问权 | 无 |

身份只来自宿主。页面不传租户、审批人或额外授权。真实接入前还需验证企业登录、租户到场景的授权关系和设计系统。当前两个合成租户都可使用五种预注册场景。用途在场景内锁定，字段只能从对应词表中选取。商家策略给出可用上限，仍受平台规则、用户指令、授权和有效时间限制。未访问外部设计站或真实商家后台，用现有项目的字体和色板，在 merchant.css 的 :root 中提供替换变量。移动端示例由宿主将 /consumer 指向 web/consumer_demo.html，同源请求 POST /api/r3/consume，仅传 scene、variant、token，仅接受 message。

## 操作与复现

1. 在本地入口选择 demo 商家运营，进入 /merchant。选择「下午健身」，取消勾选「可用器材」，点击「保存并试跑」。等待两版对照。此时生效版本仍为初始配置。
2. 比较完整率和拒选数，观察取消字段的影响。合成回归抓取的示例中，完整预览从 3/12 降至 0/12，拒选从 4/12 升至 8/12。该样例故意缩小范围以展示退化，不能据此判断真实服务质量或建议采用。可恢复勾选以另存新草稿。
3. 点击「申请变更」并确认。切换到 north 商家运营，选择相同场景，验证看不到 demo 的版本。再选择 demo 发布审批，检查待审批版本的变化。仅在合成环境中演练批准。
4. 至少登记过两个批准版本后，可在配置版本中选择历史版本，点击「创建回滚草稿」。确认后重新试跑，再申请回滚。旧授权、过期信息或已撤销任务均不会复活。若另一配置先获批，过时申请不能再生效。
5. 首次进入、切换版本和网络重试都会重新读取受限投影。同一试跑请求号重放已完成结果，同版本并发请求收到 409 时先刷新。网络中断可用同一请求号重试，运行标记超过两分钟可重新领取。失败不生成可审批报告。检查草稿及审批都在当前版本上执行。

```bash
.venv/bin/python -m pytest -q checks/test_merchant_portal.py
DBE_CHROMIUM=/tmp/chromium DBE_MERCHANT_EVIDENCE="$(mktemp -d)" \
  .venv/bin/python -m pytest -q checks/test_merchant_browser.py
.venv/bin/python -m ruff check dbe/merchant_portal.py checks/test_merchant_*.py
.venv/bin/python -m ruff format --check dbe/merchant_portal.py checks/test_merchant_*.py
.venv/bin/python -m mypy --explicit-package-bases --follow-imports=silent dbe/merchant_portal.py
```

浏览器测试使用独立的回环宿主和 SQLite 库，通过仅测试中使用的身份适配器切换角色，实际执行 context_flow.simulate。设置 DBE_MERCHANT_EVIDENCE 可以保存 merchant-empty.png、merchant-comparison.png、merchant-mobile.png 和 merchant-response.json。接口单测使用可控计数器检查双租户、错误和并发。没有生产流量、真实服务结果或外部接收方验证。

## 数字含义与示例

两版采用相同的六种情形，每种按正常复核和复核前撤权各一次。每版分母 12，完整率为完整预览数除以全部样例数。仅已通过复核但缺少合成场景预设必需字段的预览计为缺项。预设只在决策结束后检查。拒选、澄清、拦截、未触发分开计数。单例均耗时为本地整批耗时除以 12，在不同机器和运行顺序下会变化。两版均没有业务执行，故所有业务结果未评。下面节选一次合成试跑的基准汇总。

```json
{
  "n": 12,
  "complete": 3,
  "missing": 0,
  "counts": {"ready": 3, "clarify": 0, "abstain": 4, "blocked": 4, "unchanged": 1},
  "mean_ms": 25.79,
  "unassessed": 12
}
```

生效版本汇总仅统计同租户、同场景、同策略版本的任务修订，未获最终业务回执的修订计入业务未评。无样本返回 n=0，缺失值显示「—」，样本数为 1 到 4 时整组仅返回 {"n":null,"suppressed":true}。未提供逐条读取、私有数据导出或调试详情。运行、完成和失败写入租户审计链，仅保存策略版本和场景。错误响应不返回原始请求、证据或上游异常文本。

退出试验时关闭本地应用即可。旧版工作台不依赖此路由。需要保留历史回执时保留隔离数据库，不回退校验过的迁移文件。

## 消费端请求去重与回执查询

开启本地接收方且场景已有生效策略时，宿主先在同租户短事务中登记请求，然后再执行判定。迁移 007 新增独立表 r3_mobile_requests。表中仅存租户、绑定角色身份和请求号的密钥摘要、绑定本次选择和快照的密钥摘要。身份、请求号及选择内容均不以明文存入该表。保留数据库及配套密钥可跨重启查询，已有任务在升级后的首次查询仍须先核对原快照。上一版本中被跳过且完全没有留存的请求无法追溯补录。

同一身份的同一请求号更换场景或条件将收到 HTTP 409，即使原事件被判定为重复而没有产生任务。跳过事件不新增任务修订、派发、回执或商家汇总分母。预览模式不登记或执行新的消费请求。

查询原请求只核对已有回执。成功后收到更正时，消费端提示「本次安排已更正」，不会再显示早先的服务内容。执行失败时首查和重查都提示失败，未知状态仍提示稍后查询。已失效的安排优先显示失效。测试通过本地接收方模拟执行失败，既有成功回执只可按回执规则更正，不能直接改写为失败。

```bash
.venv/bin/python -m pytest -q checks/test_mobile_api.py
```
