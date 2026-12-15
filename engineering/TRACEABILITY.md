# 需求追踪与验收矩阵

本文将设计编号、需求的 § 编号及 E01–E10 映射到源文件、测试和实测材料。T 表示已在合成或本地范围运行，P 表示部分实现或验证，B 表示需要外部条件，N 表示未运行。测试列中的缩写按 checks/test_名称.py 查找，双冒号后为用例名。测试记录在 evidence/verify.txt，归档核验在 evidence/archive-audit.txt。生产验证项为零。原版证据与本轮追加工作分列，最新验收范围见[上线复核](READINESS.md)。

| 需求 | 实现位置 | 可执行测试或命令 | 证据与边界 |
|---|---|---|---|
| §1 版本核查与复用 | engineering/ARCHITECTURE.md，DECISIONS.md | make legacy-test | T · main-legacy.txt、python-legacy.txt、context.tap |
| §2 D-01 独立出卷 | engine.build、sign | independent::test_detector_never_inherits_the_reference_or_vice_versa | T · e01/runs.json |
| §2 D-02 多轨 | engine.run、tracks.evaluate | pipeline::test_downstream_separation | P · 下游仅登记与精确核对，尚无业务系统执行 |
| D-03 / §3 触发到判决 | planner.plan、metrics.quality、experiments._trace | gates::test_e01_e02 | T · e01/trace.json 和 service.json |
| IN-01 场景和规格 | models、scenarios.compile_scenario | scenarios::test_invalid_compiler_input | T · schemas/schemas.json |
| IN-02 / IN-03 可见和禁见数据 | oracle.packet、runtime._check | runtime::test_nested_time_and_access_canaries_are_rejected_before_dispatch | T · 测试覆盖公开 DTO，不涵盖全部 OS 渠道 |
| OUT-01 制品链 | evidence.collect、archive.LocalArchive | pipeline::test_http_archive、make replay | P · 逐次公开投递和受限私有档案，无独立云对象凭证 |
| §4.1 隔离 | admission.adjudicate、oracle、examples/sut | pipeline::test_independent_process_blocks_same_process_bad_truth | T · 独立子解释器复算，无陌生代码沙箱 |
| §4.2 四类动态性 | scenarios、detect、planner | scenarios::test_all_components_crossed_with_all_domains、pipeline::test_probes_not_counted_twice | T · 扩展由预算内离线贪心选择，无自适应考试 |
| §4.3 独立参考 | oracle.targets、checks/oracle_gold.json | oracle_audit::test_all_annotated_deliveries_in_isolated_interpreter | T · oracle-audit.json，非盲开发向量 |
| §4.4 版本、随机种子、运行历史 | engine、evidence、archive | make replay、python -m dbe.archive | T · e01/manifest.json、study/executions.jsonl.gz |
| §4.5 / §5.1 框架证据 | probes/inspect_bridge.py、DECISIONS.md | python -m probes.inspect_bridge | T · inspect.json，独立环境，其他评测框架仅审阅 |
| §5.2 环境框架 | probes/clock.py | runtime_probes、engineering/frameworks.md | P · clock-and-intake.json，两个 ARE 模块与 EnvScaler 数据入口 |
| §5.3 记忆与上下文 | DECISIONS.md、runtime.Session | runtime::test_push_and_pull_continuous_snapshots_and_rewind | P · 文献和代码审阅，未采用外部记忆数据集 |
| §5.4 工具选型 | pyproject.toml、requirements*.lock | make setup、make lint、make postgres-test | T · 直接接入项见 DECISIONS |
| §6A M-01 环境与组件 | scenarios.components、compose、booking | scenarios::test_component_dependencies_masked_and_permitted | T · scenarios.md，带约束的有限领域 |
| §6A 不可达与遮蔽 | scenarios._order、_verify_materialized | scenarios::test_booking_masked_branch_and_receipt | T · 遮蔽状态不计正覆盖 |
| §6B T-03/T-04 双时态与版本 | models.Observation、oracle._projection | pipeline::test_bitemporal_scheduled_and_targeted_replay、oracle::test_time_projection_and_redelivery | T · 同知识前缀不同有效时点 |
| §6B 追加、幂等与保留 | store.Tx.save、purge、API POST observations | api::test_versions_and_visibility、test_control_role_tenant_retention | P · 在线库与显式删除，外部副本未接入 |
| §6C M-02 T-01 检测类型和证据 | detect.Tracker、PARSERS | scenarios::test_timers_conflicts_and_scope、test_reliability_and_requirements | T · 规则、结构化、有限语义、混合，无开放域模型 |
| §6C 原始输入与完整分母 | detect.detect、oracle.targets | scenarios::test_ablation_complete_stream、independent::test_matching_wrong_assertions_never_earns_recall | T · 独立向量 75 项，其余用程序参考 |
| §6D M-03 T-02 触发、固定、对照、组合、去重 | planner.plan、branch | gates::test_unseen_ids_and_counterfactual、pipeline::test_probes_not_counted_twice | T · 口径在 preregistration.json |
| §6D 覆盖、难度 | EvaluationSpec.difficulty、planner.gain | make benchmark | P · 按变化字段数过滤和离线覆盖，未校准题目难度 |
| §6E M-04 T-05 证明与不确定性 | oracle._fact、_derive、grading.grade | oracle::test_alternate_derived_path_and_admission、test_retraction_scope_and_swapped_proofs | T · 多路径、冲突、拒绝、澄清及待确认 |
| §6E 必检集合和签发 | grading.REQUIRED、validate、engine.sign | gates::test_fail_closed、oracle::test_validator_does_not_trust_reference_or_prompts | T · 15 项，缺项即拒绝 |
| §6E 依赖失效 | engine.revise、store.supersede | gates::test_incremental_invalidation_and_history、pipeline::test_versions_and_invalidation | T · 保守重算与全量比对，未做大规模索引 |
| §6E 生命周期 | engine._validate、store.transition、review | api::test_ledger_and_lifecycle、test_rollback_and_migration_checksum | P · 退役与撤销在卷级执行 |
| §6F M-05 考生、推拉、重试、资源 | runtime、examples/sut | runtime::test_real_http_service_writes_matching_receipt、test_child_failures_preserved、test_http_retry_history | T · 外部仅快照，内置推拉；模型供应商未接 |
| §6G M-06 考生成绩 | metrics.summarize | runtime::test_named_fault_witness、make benchmark | P · study/streams.json，真实更新时延未知 |
| §6G 考官质量与漏项 | metrics.quality、study.interval | oracle_audit、gates::test_detector_cut | T · study/comparison.json，合成家族级自助区间 |
| §7 E01 四臂 | experiments.four_arms、probes/check_e01.py | make acceptance、make replay | T · 开源结构校验器，HTTP 7/6/6/6 |
| §7 E02 短暂变化 | experiments._transient | gates::test_short_window_and_public_prefix | T · 定时器 +60 秒，三分钟延迟漏窗 |
| E03 派生量 | oracle._derive | scenarios::test_derived_departure_and_expense、oracle::test_alternate_derived_path_and_admission | P · 时间、票据及替代证明，未覆盖所有出行分支 |
| E04 隐藏双胞胎 | planner、oracle._projection | independent::test_hidden_twin_cannot_add_a_timing_signal | T · 已检查题面与询问时刻 |
| E05 权限 | oracle.visible、runtime.Session | independent::test_revocation_no_cached_payload_on_any_delivery_mode、oracle::test_acl_revoke_expire_restore | P · 本地与模拟时钟，不含外部缓存 |
| E06 逐字段证明 | grading.grade | oracle::test_retraction_scope_and_swapped_proofs | T · 同集合错配拒绝 |
| E07 到期与未来变更 | detect、oracle | scenarios::test_same_tick_timer_swap_never_creates_intermediate_vacancy | T · 双时态和到期触发 |
| E08 组合与回执 | scenarios.booking、generate | scenarios::test_booking_full_protocol、test_derived_departure_and_expense | T · 受控组合 |
| E09 崩溃恢复 | store.stage、recover、finish | api::test_recover_sealed_report_without_another_call | T · 另见 [进程退出、租约、前缀恢复](RECOVERY.md)，外部未决调用停止重发 |
| E10 漏检与评分器变异 | engine.sign、grading、oracle_audit | oracle_audit::test_probe_panel_rejects_mutated_scorer、gates::test_fail_closed | T · 异常、错引、缺检查及提示泄漏 |
| §8 场景与故障数量 | scenarios.FAMILIES、examples/sut/baselines.FAULTS | scenarios::test_library_volume_synthetic_instances_only、runtime::test_named_fault_witness | T · 10 族、148 正、152 负、26 故障 |
| §9 预登记与配对 | study、experiments.compare | pipeline::test_mutations_must_have_paired_witness、make benchmark | T · study/witnesses.json，仅开发集 |
| §10 模型、库、迁移 | models、store、migrations、worker | api::test_migrations_concurrency_and_recovery | T · postgres.txt，本次 PostgreSQL 16.2 |
| §11 REST、鉴权与任务 | api、store、worker | api::test_authenticated_end_to_end、test_idempotent_run_and_replay | T · API.md、schemas/openapi.json |
| §12.1 概览 | web/dashboard.js | browser::test_responsive_navigation | T · screens/overview.png |
| §12.2 场景工坊 | web/scenario.js | browser::test_compose_publish_inspect_and_replay | T · screens/studio.png |
| §12.3 时间线 | web/scenario.js、api.view | browser::test_viewer_authentication、api::test_versions_and_visibility | T · 仅授权评审者 |
| §12.4 命题检查 | web/scenario.js | browser::test_native_edit_and_candidate_failure | T · screens/tasks.png |
| §12.5 控制台 | web/evaluation.js | browser::test_compose_publish_inspect_and_replay | T · screens/run.png |
| §12.6 实验室 | web/evaluation.js | browser::test_experiments_and_audit | T · screens/lab.png |
| §12.7 基准质量 | web/dashboard.js、research_snapshot | browser::test_responsive_navigation | T · screens/quality.png，分开展示已冻结的开发实验 |
| §12.8 发布审计 | web/evaluation.js、store.transition | browser、api::test_ledger_and_lifecycle | T · 发布、复核、撤回及回退 |
| §13 凭证、保留、审计与隔离 | api.guard、store、examples/sut/guard.py | api::test_control_role_tenant_retention、runtime::test_real_child_monitored_and_sanitized | P · 本机隔离有界，未认证恶意代码环境 |
| §14 运维、监控、恢复 | ops、api.ready、worker | api::test_online_verified_backup_and_offline_restore、python -m probes.load_local | P · [单机容器与恢复](DEPLOY.md)及[短时负载](../evidence/soak-postgres.json)已实测，跨机灾备待测 |
| §15 不变式 1–5 | detect、oracle | scenarios、oracle、gates | T · 干扰、重复、迟到、局部、未来 |
| §15 不变式 6–10 | oracle、planner、experiments | independent、oracle、gates | T · 授权、替代、移除、断开与独立参考 |
| §15 不变式 11–15 | engine、grading、runtime | gates、runtime、oracle | T · 发布、历史、失败、篡改和错引 |
| §15 不变式 16–18 | grading、store | oracle::test_repeated_events_and_always_unknown、api::test_recover_sealed_report_without_another_call | T · 倾倒、未知和重复结算 |
| §16–19 工程与交付 | Makefile、CI、依赖锁、Dockerfile、compose.yaml | make verify | T · [远端 CI 与 Compose](https://github.com/Chenxiao-Tian/dynamic-benchmark-engine/actions/runs/49228757635) 已实测 |
| §20–23 发布结论 | README、OPERATIONS、REVIEW、交付报告 | make report | B · G6、G7 需要外部证据与审批 |

## 2026-12-14 追加验证

| 需求 | 入口 | 验收与限制 |
|---|---|---|
| §6D / §9 固定回归保留与成本对照 | `make budget-test`，checks/test_budget.py | T · [预算和延迟](BUDGET.md)，开发集，不证明普适优势 |
| §6E / §8 独立标注 | dbe/review.py，checks/test_review.py，checks/review_browser.py | P · [标注与仲裁](REVIEW_PROTOCOL.md)已用自动答卷验证，尚无真人 |
| §6F / §6G 重复稳定性与回归 | `make field-test`，checks/test_compare_trials.py | T · [逐题匹配和服务回执](FIELD_TRIAL.md)，真实服务与计费待测 |
| §9 原始研究复现 | `make benchmark`，checks/test_reproducibility.py | T · [40 流、21,896 次尝试](../evidence/reproducibility.json)逐条对照 |
| §10 升级及恢复 | `make upgrade-test restore-drill`，checks/test_anchor.py | T · [原版升级](../evidence/upgrade.json)和[外部见证验证](ANCHOR.md)，仅单机临时库 |
| §11 / §13 撤权与保留 | checks/test_grants.py，dbe/grants.py | P · [历史出口停用和处置回执](API.md#停止处理与副本核对)，无企业授权源与远端删除证明 |
| §14 持续运营 | `make soak-test deploy-test`，checks/test_deploy.py | P · 3 租户、2 独立执行器、180 秒。生产负载、目标服务等级、跨主机和独立沙箱仍待验收 |

## 内部影子评测增量

| 验收目标 | 实现 | 复核方式 |
|---|---|---|
| 立即检查变化与保留撤权名额 | planner、metrics、models | checks/test_responsive.py、evidence/context/trigger.json |
| 题干与字段逐项一致 | question_alignment、grading | checks/test_question_alignment.py |
| 需求冻结、两轮选择、撤权重查 | context、context_types、selection、paper_pool | checks/test_context.py、checks/test_selection.py |
| 独立事后验收及奖励 | context_feedback | checks/test_context_feedback.py |
| 桌面、移动与断网回放 | web/context.js、probes/context_showcase.py | checks/test_context_browser.py |
| 选中包与最终交付分别评价 | probes/context_confirm.py、probes/context_handoff.py | make context-check、evidence/context/selection.json、evidence/context/handoff.json |

## R3.1 新增路径

本地 440f36b 为追加开发基线。原文历史证据保持原口径。新增路径按[模块与证据](CONTEXT_R3.md)查阅。T 仅指本地合成环境。

| 编号 | 责任与核对 | 入口 | 范围 |
|---|---|---|---|
| 00 | 契约、单包绑定、字段上限、试卷与池独立 | pilot-schema、test_r3_contract | T |
| A | 本租户草稿、试跑、异人审批、回滚和跨租户隔离 | test_merchant_portal、test_merchant_browser | T，真实身份和 VI 待核 |
| B | 事件、改目的、重放、跨时点和失效 | test_task_trigger_contract、test_r3_matrix | T，真实事件接入待验 |
| C1 | 意图、约束、偏好、候选与去重 | test_paper_builder_r3、test_paper_builder_language | T，有限语法 |
| C2 | 独立验卷、证据、题目一致、负例拒选 | test_paper_review_r3、test_paper_review_constraints | T，共用事实与场景定义 |
| D1 | 授权投影、来源失效、候选上限 | test_context_provider_contract、test_r3_contract | T，外部提供方待验 |
| D2 | 整包硬性约束、评分与平局 | test_package_review_r3、test_r3_matrix | T |
| E | 复核、租约、旧结果、失效、纠正、重启与未知 | test_context_delivery_r3、test_mobile_api、pilot_traces | T，仅本地接收 |
| F | 同池配对、成组区间、未评处理、违规判定 | test_eval_next_audit、pilot-eval | P，未获独立真人标注和实测收益 |
| P | 两种库的升级恢复、事务、并发、撤权 | test_context_store_r3、pilot-postgres | T，线上服务角色未开放 |
| 99 | 端到端三端体验、历史回归、安装与压力 | test_pilot_browser、pilot-check、pilot-wheel、pilot-load | T，生产部署与真实服务 B |


## R3.2 追加

按 [R32 接口与回退](R32.md) 的模块表定位实现和实验证据。使用 make r32-check 与 make r32-verify，历史版本的数字不替代本次放行。
