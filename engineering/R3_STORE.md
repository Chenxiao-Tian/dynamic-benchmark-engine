# Context R3.1 持久化契约

基线 440f36b，入口先执行现有 db.migrate()。所有方法属于 dbe.context_store.ContextStore(db: Store, tenant_id: str)，异常 dbe.store.Conflict 或 LookupError。所有 ID 是可信入口指定的合成标识，时间 at 为带时区的整秒字符串。本地试验默认版本字符串为 default，仅限从未批准过其他版本的场景。方法使用独立短事务，禁止在事务中调用业务服务。

## A

- active_policy(scene) -> dict|None，policies(scene) -> list[dict]（新在前）
- draft_policy(scene, config:dict, actor:str, token:str) -> dict。config 为 purpose 和 allowed 两项
- rollback_policy(scene, version:str, actor:str, token:str) -> dict。克隆历史已批准版本为待审批草稿
- request_policy(scene, version:str, actor:str) -> dict。A 先核验合成试跑通过
- approve_policy(scene, version:str, actor:str) -> dict。必须独立审批
- policy 包含 scene, version:str, status (draft/requested/approved/superseded), config, base_version:str|None, rollback_of:str|None, created_at:str
- summary(scene, policy_version:str|None=None) -> {n:int|None, suppressed:bool, counts:dict[str,int], mean_ms:float|None, unassessed:int|None}。n 为任务修订总数，counts 按决策状态分组，unassessed 为无最终执行回执数。0 < n < 5 隐藏整组。试跑由 A 单独汇总

## B 与总控

- current(task_id) -> dict|None。展平 Binding 字段加 at, status, reason, plan_id, decision_id
- advance(binding:Binding, expected_revision:int, event_id:str, at:str, status:str='waiting', reason:str='') -> bool。初始 expected_revision=0，重复 False，先落后计算，at 非递减
- decide(binding, status:str, reason:str, plan_id:str='', decision_id:str='') -> None。ready 要求两个标识
- invalidate(binding, reason:str) -> None
- event(binding, stage:str, status:str, reason:str='', elapsed_ms:int=0, at:str|None=None) -> None。阶段与状态限定，未知原因脱敏

## E

- enqueue(binding, plan_id:str, decision_id:str, projection:dict, delivery_id:str|None=None) -> dict。projection 只含 key -> str value，仅保存校验摘要。调用方负责同版本重建与复核。默认分配稳定 delivery_id，重试复用
- delivery(delivery_id:str) -> dict。返回 delivery_id, task_id, revision, status, attempts, invalidated:bool, reason 等元数据，不返回租约凭证
- claim(delivery_id:str, worker:str, lease_seconds:int=120) -> dict|None。仅 queued 与租约过期的 claimed 可领取，成功另含 lease_token:str。并发抢占失败或不可用返回 None
- dispatch(binding, delivery_id:str, lease_token:str, projection:dict) -> dict。事务中再次核对版本、租约及内容，状态变 dispatched，提交后方可发出。过期 dispatched 查询后转 unknown，不自动重发
- unknown(delivery_id:str, lease_token:str) -> dict。在途结果不确定。retry(binding, delivery_id:str, *, confirmed_absent:bool) -> dict 仅接收方权威确认未执行才允许重排
- receipt(delivery_id:str, receipt_id:str, status:str) -> dict。status 为 received, succeeded, failed, corrected，按回执编号幂等。已派发再失效的迟到回执只关联历史交付，invalidated 保持 true
- receive_local(delivery_id:str, projection:dict) -> bool。一次性模拟业务处理登记，重复 False。local_received(delivery_id:str) -> bool。仅限本地幂等接收演练

## 一致性和边界

- SQLite 沿用 WAL 和 BEGIN IMMEDIATE。PostgreSQL 沿用租户级事务锁，租期使用数据库时钟。一次写入失败，任务推进、旧决策和领取资格的失效、审计事件一起回滚。跨租户不会共享任务、待发送、回执、事件或幂等键。同一个数据库仍由受信任的应用进程访问，没有为本地演示开放数据库用户或新网络服务。
- 006 至 008 仅增加 r3 前缀表，旧迁移及既有角色授权不变。主键为租户、任务、修订。复合外键限定上一个修订的场景、主体、接收方、实体及用途。唯一索引限制每个任务最多一个有效修订、每个修订最多一条交付、每个场景最多一个已经批准的策略。事件标识按租户和任务去重，修改请求再复用同一标识会冲突。重试需要原库的签名密钥。
- 先提交 waiting，再执行耗时计算。新修订立即使旧修订及其未发送记录失效。旧计算返回时无法覆盖新结果。中断在 waiting 时不会自动发包，可信入口需重建相同快照并继续，或签发新事件推进下一修订。重放相同事件没有二次提交效果。
- 草稿取当前生效版本为基线。申请和独立审批时都核对基线。审批切换版本同时失效同租户同场景的旧任务。回滚仅复制配置为新的待审版本。身份、角色及已完成的合成对照由商家入口核验。P 再核验审批者与创建人和申请人均不同。
- current 返回 invalidated 和 invalid_reason。失效后当前状态对调用方为 blocked，历史审核结果仍可统计。明确撤权使用 invalidate(binding,"revoked")。迟到撤权必须与已登记的历史 Binding 完全匹配。它会使同一租户、同一任务、同一授权版本的在用修订失效，后续相同授权版本无法再次变为 ready。其他授权版本需要上游重新验证。字段过期与一般复核失败不会永久封禁整项授权。
- 每次 claim 使用新的租约凭证。dispatch 对版本与投影摘要再次核验并记入派发意向，真正的业务调用在提交之后。接收、结果确认、纠正和已失效分别记录。派发后崩溃时，租约过期由下次查询或领取触发 unknown。未知状态只查证。确认接收方未执行，且本地未见已接收记录时，才允许原编号重排。本地接收方用同库唯一键模拟执行并留存处置标识。接收后撤权会写 disposed_at，保留曾经接收的事实。真实对端若不支持相同幂等键、状态查询和处置回执，无法保证跨系统仅执行一次，也无法收回已离开本机的副本。本次演练没有真实外部发送。

## F 与保留期限

内部方法 events(task_id, revision=None) 按修订和事务内事件序号读取。阶段与状态取限定值，原因码未识别时保存 other。event_at 为上游提供的逻辑时点，缺省取任务快照时点。recorded_at 为本机记录 UTC 时间。elapsed_ms 按协调器累计毫秒计算，汇总时取每修订最大值再求平均。内部投影包含契约、策略、场景和修订，追踪、快照、授权、计划、决定、交付引用分别转为租户级 HMAC。商家只得到聚合，分母为已写入的任务修订。未创建修订的跳过事件不进入这一分母。业务执行未知时不算执行成功或失败。

P 不写入原始指令、原始观察、凭证正文、投影值、隐藏标签或接收端结果正文。合成主体范围和引用保存在任务表，用于比对和拒绝陈旧版本。操作人、请求键、回执标识及待发送内容只存校验摘要。撤权时取消未派发记录、收回租约并记录接收端处置，调用方同步丢弃内存中的许可和投影。不可只删除撤权记录或幂等键后恢复发送。

演练使用独立短期库，测试进程或演练结束时移除整个临时目录，异库恢复验证在此之前完成。手工试点的持续库没有自动清理任务。试点结束、停写且未知回执全部对账后，按隔离库生命周期一并清理任务链、试跑数据、密钥和备份。若仍需复核，只保留不含原始业务字段的最小阶段记录或汇总。演练 JSON 的 trace_id 为新生成的随机编号，delivery_id 为派发校验摘要。它们仅供内部串联演练，不能作为商家或用户返回值。

## 升级、恢复和回退

1. 停止入口和领取进程，备份旧库及配套密钥。使用原有 Store.migrate 在隔离库执行 001–008。重复执行只核验旧校验和。动态接收试点只在本地隔离库启用。原 PostgreSQL 的 dbe_app 角色未获 006–008 新表权限。
2. SQLite 用在线备份接口，PostgreSQL 用 pg_dump 与 pg_restore。恢复到另一个空库后校验全部迁移、旧审计、已接收交付与重复事件。旧快照之后的撤权、在途交付与接收凭据必须先在可信来源对账。不要把恢复库直接切成发包实例。
3. 回退时先关闭新入口。保留 006–008 和数据，当前构建仍可单独运行旧工作台。若必须退至只识别 001–005 的二进制，使用迁移前的一致备份和同一密钥，在独立库验证旧版，并保留新库离线供对账。旧版严格校验会拒绝装有新迁移的库。不要篡改校验表、回删新表或恢复旧授权来绕过检查。

## 复现

在仓库根目录执行。PostgreSQL 测试从 PG_BINDIR、PATH 或 pgserver 读取服务器工具，以非特权用户创建一次性回环实例，每个用例新建独立数据库。不会连接已有数据库。最后一个命令需要新的输出文件名。

```bash
.venv/bin/python -m pytest -q checks/test_context_store_r3.py
DBE_R3_PG=1 .venv/bin/python -m pytest -q checks/test_context_store_r3.py
.venv/bin/python -m checks.pg_integration
.venv/bin/python -m probes.pilot_traces --out /tmp/r3-pilot-first.json
```

双库独立用例覆盖重复迁移、旧库升级、三进程抢领、租约超时、同任务并发更新、插入失败整体回滚、接收后进程硬退出、迟到回执、租户隔离、同授权撤权、审批回滚、最小阶段投影、异库恢复。测试通过修改隔离数据的租约时间模拟超时，不测真实等待时长。旧控制面另跑现有 pg_integration。

演练经实际商家路由完成 12 组合成对照、提交申请、独立批准。随后执行四条轨迹。每次重跑编号和耗时可能不同。

| 场景 | 交付结果 | 本地接收记录 |
|---|---|---:|
| 生效策略下正常接收 | queued → claimed → dispatched → received → succeeded | 1 |
| 排队后撤权 | claimed → invalidated，复核阻止派发 | 0 |
| 45 分钟更正为 20 分钟，旧版本迟到 | 旧版 invalidated，新版 succeeded | 1 |
| 接收后丢回执，另起进程对账 | unknown → received → succeeded，重试不增加接收 | 1 |

## 复核补充

007 记录本地体验请求的指纹，覆盖不创建任务的重复事件。008 保存每个任务的撤权事件摘要。重新执行时，可信源必须提供已知的相关撤权历史。仅传入已经更新的事实无法隐式恢复旧授权。通过受信的后续恢复授权事件及完整历史重新评估。任务、主体、用途、租户和接收方必须一致。撤销与处置可在交付之后到达，因此保留接收历史与失效标记，另记已处置的时间。

限制为同一测试租户的同一个任务。线上仍需要来自授权服务的完整通知、跨任务失效、外部执行方对账与数据保留协议。当前没有常驻消费进程。已领取但无回执时只有本地接收记录可确定是否执行。执行结果未知须保持未评。
