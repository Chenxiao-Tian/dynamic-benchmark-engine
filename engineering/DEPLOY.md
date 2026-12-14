# 独立部署与恢复验收

本演练只使用合成输入和自建临时数据库。适合在合并前和发版候选环境运行。已有数据卷的操作见[运维说明](OPERATIONS.md)。

## 两条可复验路径

在项目根目录运行 `make setup`。第一条路径还需要 PostgreSQL 的服务器及客户端程序，可按 [README](../README.md) 设置 `PG_BINDIR` 或安装可选的 pgserver。第二条路径使用本机 Docker Engine 和支持 `up --wait` 的 Compose，首次构建需访问镜像仓库及包源。

```bash
PYTEST_ADDOPTS='-k test_deploy' .venv/bin/python -m checks.pg_integration
.venv/bin/python -m probes.deploy --output "$(mktemp -d)/deploy.json"
```

| 路径 | 运行边界 | 通过条件 |
|---|---|---|
| 独立进程 | 真实 HTTP、独立 API 与执行器、SQLite 以及临时 PostgreSQL | 同租户配置检查、迁移比对、最小权限断言、重启后重判。PostgreSQL 分支另用 `pg_dump` 和 `pg_restore` 切换到同一集群的空库 |
| Compose | PostgreSQL、一次性迁移、API、执行器四项服务 | 需要镜像构建、真实容器健康检查、宿主回环端口访问、逻辑恢复、容器重建和完整业务断言全部成功。清理成功后才写出 JSON |

2026-12-14 在本机 Python 3.12.16、PostgreSQL 16.2 下第一条路径 4 项通过。另在 [GitHub Actions](https://github.com/Chenxiao-Tian/dynamic-benchmark-engine/actions/runs/49228757635/job/151447449052) 使用 Compose 2.38.2 跑通第二条路径，恢复报告与离线重判均逐项一致。后续变更需核对对应提交的 CI。两条路径都未覆盖跨主机故障、异地备份、真实用户数据、第三方模型账单或不受信代码。

## 业务断言

1. [部署探针](../probes/deploy.py) 生成随机工程名、独立临时凭据及回环端口。它显式指定仓库 Compose 文件，忽略已有 `.env`、`DBE_*` 和 `COMPOSE_*` 配置。数据库及项目卷按工程名隔离。
2. PostgreSQL 就绪后，[迁移进程](../dbe/deploy_db.py) 应用有序迁移，设置受限运行账号。API 和执行器均要求迁移文件与数据库记录集合及内容摘要完全相同。运行账号不拥有表，禁止改写迁移历史以及删除审计记录。运行账号密码变更需另做有计划的轮换，重跑迁移不会重置已有密码。
3. 启动 API，关闭内置执行器和演示填充。通过 HTTP 发布 E02 瞬态聚餐并以同一幂等键提交两次。要求仅有一个排队作业。启动[独立执行器](../dbe/deploy_worker.py)，要求规则考生得 7/7、七条检查点与答卷逐条相同、审计链有效。
4. 停止写入进程，将 PostgreSQL 自定义格式备份恢复至同一集群的新库。Compose 路径重建容器并核对控制服务当前连接的数据库名。两条路径都逐项比对旧报告、检查点和审计记录。用同一幂等键重提，必须返回原作业。离线重判与旧报告必须完全一致。
5. 再运行忽略局部更正的考生，要求 6/7，唯一失败时刻为 09:23。全程只允许两个作业且审计链有效。若任一断言失败，退出码非零。自动探针只移除本次随机工程的容器、网络、卷及本地构建镜像。

## 运维判断与回退

- API 的 `/readyz` 检查本进程门禁和数据库。独立执行器另有启动验收、主循环心跳、线程存活及数据库查询。即使这些检查通过，仍需要检查实际队列消费和最长等待时长。部署探针使用整个作业的完成结果做最终依据。
- 迁移失败或执行器不可用时，先停止流量。用 `docker compose stop control worker` 停止写入及消费，保存数据库卷和审计记录。排查迁移摘要、登录配置、租户列表及队列状态。不要手动改迁移表或将未确认的外部作业批量重发。
- 需要回退时，独立恢复升级前备份，核对对应应用版本、签名身份、撤权记录、审计锚点及未结作业。同一时刻只允许一套写入进程。验签、重判、授权和队列复核全部通过后再切换。若升级期间有新写入，先完成对账。反向覆盖原数据库会丢失新状态。
- 执行器可以访问考试材料、应用数据库和签名密钥，只允许受信实现。环境变量、浮动基础镜像标签、同一宿主机、共享应用账号及无故障转移均为本集成环境的限制。真实生产放行需要独立身份、受管密钥、网络边界、隔离执行环境、备份恢复和经业务确认的服务目标。

## 开源实现参考

- [Harbor 多容器任务](https://docs.harborframework.com/tasks/multi-container) 与 [Compose 启动顺序](https://docs.docker.com/compose/how-tos/startup-order/) 用于设计服务健康依赖和一次性迁移。另参阅 [Harbor 独立判分环境](https://docs.harborframework.com/tasks/separate-verifier)。本实现拆分了调度和执行，仍需另建隔离的考生环境才能运行陌生实现。
- [Inspect AI 环境管理](https://inspect.aisi.org.uk/sandboxing.html) 用于设计一次性工程名、限制资源、清理及避免挂载主机目录。DBE 直接使用 Compose，无需额外安装 Inspect 或 Harbor。
- PostgreSQL 16 的 [pg_dump](https://www.postgresql.org/docs/16/app-pgdump.html) 和 [pg_restore](https://www.postgresql.org/docs/16/app-pgrestore.html) 定义逻辑备份与恢复行为。在线上跨集群恢复前，需另行管理角色、密钥及授权。
