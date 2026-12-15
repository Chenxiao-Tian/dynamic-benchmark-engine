# Totem 动态评测 · R3.1 本地集成

R3.1 从私有工作树的 `440f36b` 追加独立入口，保留原有工作台、/api/v1/context、旧实验和所有历史数据。本版只处理合成信息。消费者获得已确认的服务状态，内部人员才能查看试卷和引用，商家只能配置本租户的场景上限并查看合成试跑及汇总。

## 本地启动

Python 3.12、GNU Make，依赖来自 requirements.lock。首次安装用 `make setup`。运行 `make pilot-preview` 可预览。运行 `make pilot-demo` 明确允许已审批的合成策略在进程内接收。二选一，浏览器打开 [本机入口](http://127.0.0.1:8765/)。端口占用时传入 `PILOT_PORT=8766`。默认独立库在 .local/r3/pilot.sqlite。演示身份切换只用于本地联调，不具备真实身份鉴别能力。请勿代理到公网。

1. 选择示例商家、内部评审，比较“下午健身”的开始任务、事实更正、目标切换。检查参考从 45 分钟变为 20 分钟、静音独练的考点，以及授权撤回时的空预览。查看默认单卷。再试 50 份上限，核对实际去重后的卷数。
2. 选商家运营，保留默认字段，保存并试跑。检查对照与候选各 12 个位置，再申请变更。返回入口切换为商家审批，独立确认。切换为北区商家可验证作用域互不影响。
3. 同一租户进入移动端，提交更正时长。只有显式开启本地接收方且已有批准版本时才会模拟执行。同请求号重试只能查询原任务，无法换场景。完成至少 5 次有效修订后，返回商家查看匿名汇总。小样本抑制仅为演示策略，未做隐私保障认定。

## 一笔任务的前后端顺序

```mermaid
sequenceDiagram
    participant A as 商家后台
    participant B as 任务与版本
    participant C as 出卷与独立复核
    participant D as 供给与整包判分
    participant E as 交付与本地接收
    A->>B: 双人审批后的字段上限
    B->>B: 任务、有效时点、授权与撤销历史
    alt 撤权或缺证
        B-->>E: 失效旧许可并停止使用
    else 有效任务
        B->>C: 原始指令与可见事实
        C->>C: 独立读需求并封存，再接收提案
        alt 无合格试卷
            C-->>B: 澄清或拒选
        else 可冻结
            C->>D: 仅评分器取得标准与参考
            B->>D: 供给方只取允许的来源记录
            D->>E: 合格包与预期字段
            E->>E: 整包复核、裁剪核对、登记与领取
            alt 确认前超时
                E-->>B: 记未知，查询接收结果
            else 已确认
                E-->>B: 受理、接收、执行或纠正
            end
        end
    end
    B-->>A: 达到样本下限的本租户汇总
```

内部预览不会入队。离线评估从固定版本、同一批输入和候选池开始，先封存条件和预测，再比较标注。结果只用于讨论下一版策略，不会回写当次试卷。跨模块以 `Binding` 和服务端 `Permit` 绑定。阶段事件关联版本及追踪号，供内部对账。消费者响应只含 `message`。商家 API 无权设置授权、参考值、试卷权重或回执结果。对外未开放这条链路。

## 模块与责任

| 编号 | 输入和输出 | 验证入口 |
|---|---|---|
| 00 | [JSON Schema、接口及合成实例](r3/contracts.json)，R3.1 标识、任务范围、快照摘要、许可 | make pilot-schema、checks/test_r3_contract.py |
| A | [场景配置与角色](R3_PORTAL.md)，草稿、配对试跑、异人审批、版本回退 | checks/test_merchant_portal.py，checks/test_merchant_browser.py |
| B | [事件与版本](R3_TRIGGER_PROVIDER.md)，首发、重组、刷新、停止、澄清、跳过 | checks/test_task_trigger_contract.py，probes/context_pilot.py |
| C1 | [解释与出卷](R3_C1.md)，从目标提取硬条件、偏好、禁项，按预算生成实质不同的卷 | checks/test_paper_builder_*.py |
| C2 | [独立验卷](R3_C2.md)，独立提取要求、校验证据、剔除坏卷、冻结标准 | checks/test_paper_review_*.py |
| D1 | [受限供给](R3_TRIGGER_PROVIDER.md)，原子记录、当前授权、版本和数量上限构成候选池 | checks/test_context_provider_contract.py |
| D2 | package_review，整包校验证据，再比较必需项、有效偏好、包长度及稳定顺序 | checks/test_package_review_r3.py |
| E | context_delivery、context_receipts、context_fence，复核、最小化投影、接收对账与事后处置 | checks/test_context_delivery_r3.py，probes/pilot_traces.py |
| F | [独立合成试验](../probes/context_eval_next/README.md)，成组配对、效应区间、覆盖上限 | make pilot-eval，checks/test_eval_next_audit.py |
| P | [存储](R3_STORE.md)，有序修订、原子失效、队列、租约、去重、恢复、审计 | make pilot-postgres，checks/test_context_store_r3.py |
| 99 | 本地宿主、浏览器、三端实测、安装、负载和全量复核 | make pilot-check pilot-wheel browser-test pilot-load |

## 两轮决策的界面含义

- 试卷由硬性检查和预设评价组成。健身时长更正样例有三个必需维度和一个偏好。含分组提示的卷在覆盖、偏好和核验成本上分别得 30、2、−4，合计 28。另一份只考必需维度，合计 27。此处没有使用任何考生的成绩。规则仅在有限语法内工作，两个读取器仍共享词表范围、合成数据及证据规则，可能同时误读。
- 候选先通过整包校验。即使出站会丢掉一个字段，只要原始包中该字段过期、无效或被禁止，整个包都淘汰。完整必需项各计 10，命中卷内有效偏好各计 2，等分优先字段少的包，再比较字段序与标识。没有合格包就拒选。试卷 28 分与包 32 分有不同含义，不得相加。
- 预览状态包括等待候选、待澄清、无变化、拒选、拦截、可预览。实际交付另有排队、领取、派发、接收、成功、失败、纠正和未知。未知须查证。已接收后撤权保留历史效果，登记停止使用，不能保证撤回真实外部副作用。迟到撤权在判重前执行。008 表按同租户、同任务和相同主体范围保存撤销事件摘要，缺失已知撤销历史会被拒绝。跨任务或跨设备的授权同步仍依赖真实授权服务。
- 默认单卷适用于本地商家试跑和移动端模拟。内部工作台显式设置 1 或 50。技术接口 Demo 和 Task 为沿用旧实验默认值，未指定 count 时仍取 50，产品路径显式传 1。试验预算是上限，简单任务可能只有一两份实质不同的试卷。业务默认不外发。

## 验收与回退

```bash
make lint test schema-check
make acceptance context-check context-replay
make pilot-check pilot-roundtrip pilot-eval pilot-wheel
make browser-test postgres-test pilot-postgres
make pilot-load
make legacy-test replay benchmark archive-audit
make field-test upgrade-test restore-drill budget-test soak-test
```

单独运行 `make pilot-roundtrip` 即可重建五场景的合成审批、移动端请求、派发前撤权及更正后撤权竞态。结果保存在命令末尾打印的独立目录。此命令用同一应用的 HTTP 测试客户端，不包含浏览器测试。

浏览器需要 Playwright 并安装 Chromium，或提供 DBE_CHROMIUM。PostgreSQL 回归需要非特权用户及 PG_BINDIR 指向的服务器工具。升级演练从 Git 历史读取早期树，单独的源码压缩包没有历史对象。另有 `make deploy-test` 需要可用的 Docker Compose，只覆盖原有服务。旧工作台测试不能替代 R3.1 的本地业务验收。公开回归可以复算，非公开留出只交付汇总及封存指纹。

在测试租户推进前必须明确真实 Totem 来源适配、商家身份与租户校验、授权更新和撤权时限、接收方幂等与对账、跨进程恢复、首要效益指标、时延与成本预算。没有满足准入条件时继续使用离线预览。停用本版时先停本地进程，保留对账信息。旧入口 `make demo` 使用原有路径。已应用增量迁移的数据库不能直接交给旧版应用，按存储文档在隔离库恢复。
