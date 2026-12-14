# 部署、隐私与故障处理

## 本地演示

在 Linux x86-64 和 Python 3.12 上运行 make setup 及 make demo。只绑定 127.0.0.1，默认仅允许真实回环来源配合本地主机名访问，自动创建演示租户。共享主机必须配置认证。SQLite 默认文件和 32 字节密钥分别创建在 .local 目录。指定 DBE_DATABASE 可更换存储。DBE_SEED=0 关闭首次演示数据，DBE_WORKER=0 关闭本实例执行器。DBE_RPM 默认为按租户每进程每分钟 600 个请求，DBE_RETENTION_DAYS 默认 30 天。详见 [.env.example](../.env.example)。

## Compose 集成

使用支持 `up --wait` 的 Docker Compose 和专用 PostgreSQL 实例。先运行[自动部署演练](DEPLOY.md)，成功记录只对该代码版本及执行环境有效。以下命令为合成工作台创建持久数据卷。若已有旧卷，先在独立库恢复并核对备份，保留原有管理密码与签名密钥，另外生成 `DBE_APP_PASSWORD`。不要用新生成的一组凭据直接启动旧卷。

在仓库根目录新建私有配置文件，JSON 的键是工作台访问令牌。文件仅限本机使用，不提交、不发送给他人。

```bash
umask 077
python3.12 - <<'PY'
import json, secrets
with open(".env", "x") as env:
    print("DBE_PG_PASSWORD=" + secrets.token_hex(32), file=env)
    print("DBE_APP_PASSWORD=" + secrets.token_hex(32), file=env)
    print("DBE_SIGNING_KEY=" + secrets.token_hex(32), file=env)
    users = {secrets.token_hex(32): {"tenant": "lab", "role": "admin"}}
    print("DBE_TOKENS='" + json.dumps(users) + "'", file=env)
PY
docker compose config --quiet
docker compose up --build --wait --wait-timeout 120
docker compose ps
curl --fail http://127.0.0.1:8000/readyz
docker compose exec -T worker python -m dbe.deploy_worker --healthcheck
# 使用结束后运行 docker compose down，保留数据库卷
```

数据库、一次性迁移和独立执行器只接内部网络。API 另接前端网络，端口仅发布到回环地址。迁移进程以数据库管理员执行，API 和执行器使用权限受限的 `dbe_app` 账号，只核对迁移版本及校验和。应用进程以非 root 身份运行，使用只读根目录、有上限的内存、PID 和临时目录。部署默认不填充演示数据。多租户时，`DBE_WORKER_TENANTS` 必须列出令牌映射中所有租户，使用英文逗号分隔且不含空格。两端需同步更新与重启。

仅供同一信任域内的合成集成。正式部署还需将密钥交给受管服务，按摘要固定镜像，验证 TLS、企业身份网关、跨主机灾备及长时容量。

## 故障处置

| 故障 | 指示与响应 | 重启前核查 |
|---|---|---|
| 数据库不可用或迁移摘要变动 | 停止写入，移出流量，不跳过校验 | 恢复最近一致备份，核验外键与迁移序列，重放签名样本 |
| 执行器崩溃、重复投递 | 查看 jobs、checkpoint 代次和审计链，令过期租约进入恢复路径 | 已暂存完整结果的作业只补确认。旧租约不能再写入。远端结果不明时进入 dead，先向对方核对回执 |
| 部分执行、超时、畸形输出、上游中断 | 查询 attempts、调用摘要和去敏错误码。仅对连接未建立的有限重试 | 不盲重发有外部副作用的请求，不接受截断或格式错误的答卷 |
| 引用过期、权限服务异常 | 停止新调度，撤回受影响版本，冻结材料出口 | 核查权限及有效区间，重新验证与全量重建一致后签发新版 |
| 配额耗尽 | 检查 rate、token、输出字节、调用数、重试和并发限制 | 记录失败。若需要放宽预算，另建可对照版本 |
| 发布中断或验签失败 | 事务回滚、原签名版本保留。封存旧试卷 | 对照包摘要、签名、检查集合与独立重建。不得直接改库修参考 |
| 发现权限或数据泄漏 | 立即停发、限制出口、撤销令牌、保留必要摘要并通知数据负责人 | 按租户和版本确定影响范围，清理副本，轮换密钥，完成事件复盘后方可恢复 |

每次请求携带 X-Request-ID，业务日志只记录操作、状态码、耗时和异常类型。将 dbe.api、dbe.worker 的 INFO 日志接入组织日志系统，外部代理不得记录请求正文、令牌或 URL 查询内容。GET /healthz 检查存活，/readyz 检查启动门禁、数据库和启用中的内置工作线程。Compose 模式下请另看 worker 健康状态及队列进展，`dbe_worker_up` 只反映内置线程。受控 /metrics 提供低基数请求和队列统计。dbe_embedded_worker_enabled 指示是否开启内置线程，dbe_oldest_queued_seconds 为最久等待秒数，dbe_jobs 分状态计数且包含零值，二者排除已停用场景。dbe_processing_pending 是尚未清理在线副本或缺处置回执的停止令数量。告警建议覆盖门禁失败、签名失败、待执行积压、dead 作业和授权异常。告警阈值、值班责任及故障预算需真实部署后定义。

## 备份与回退

SQLite 用 [API 文档的独立密钥恢复流程](API.md)执行，恢复只写新路径。PostgreSQL 用获授权的管理主机执行以下模板，连接信息由本地受管服务配置传入。先确认恢复库为空、权限最小化且不接生产请求。[双进程部署测试](../checks/test_deploy.py)验证了本机 PostgreSQL 16.2 同一临时集群向空库逻辑恢复。下列线上跨机模板仍需在目标环境单独验证。

```bash
umask 077
PGSERVICE=dbe_backup pg_dump --format=custom --file=dbe-backup.dump
pg_restore --list dbe-backup.dump
PGSERVICE=dbe_recovery pg_restore --exit-on-error --no-owner --no-privileges --dbname=dbe_recovery dbe-backup.dump
```

保留签名密钥、迁移版本与经过验证的程序制品，三者与备份分别管理。恢复后核对审计链、租户权限、死信和调用回执，抽样重判，随后切换连接。试卷回滚只允许当前场景摘要一致且未撤回的历史卷。应用回退使用只读旧版或恢复到兼容的独立数据库，避免逆向修改现有表。

## 数据与信任

仅限合成数据。真实来源需要有处理授权、身份校验、用途限制、删除期限和追责机制。API 以租户密钥验证卷和结果，发布和审计使用 HMAC，便携实验包再签 Ed25519。示例公钥与材料放在一起，防止意外变动，不能证明第三方身份。正式审计需外部固定信任根和链头。[停止处理与副本核对](API.md#停止处理与副本核对)支持登记外部处置凭据，保留期后显式删除在线副本，未自动删除外部备份。切流前应验证[独立见证](ANCHOR.md)。

本地受信任进程与 Python 审计钩子不能隔离恶意代码。禁止让不受信脚本进入 DBE_SUT_SCRIPT。正式运行不受信工作负载时应另用具备独立身份的短生命周期虚拟机或沙箱，缺省拒绝所有网络和宿主挂载，只提供一次性最小公开输入和有界输出。签名、答案、审查材料、数据库及日志权限必须独立，验签方不执行考生代码。外部环境未验收前继续限制为可信本地样例。
