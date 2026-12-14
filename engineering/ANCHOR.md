# 租户审计见证与备份恢复演练

在恢复库接流量之前，要能回答一个问题：这份备份是否包含已在库外确认的审计历史？一份完整但过旧的备份也能通过库内 HMAC 链检查。例如，回退到第 3 条记录会丢失后来的处理停止令。此时仅校验数据库内部签名无法识别回退。

[见证工具](../dbe/anchor.py)按租户生成 Ed25519 签名回执。它沿用[集成契约](CONTRACT.md)的规范化 JSON 和现有审计链。验证时同时要求已登记的见证公钥、最新回执文件的 SHA-256、租户名和相应回执。签名密钥和数据库主密钥分别生成。工具只读审计历史，不写入审计事件，不改迁移版本。

## 复现实验

在仓库根目录以普通用户运行。默认只跑 SQLite。`--postgres` 额外启动两个独立的临时 PostgreSQL 集群，绑定随机回环端口，分别作为来源和恢复目标，使用 `pg_dump -Fc` 和 `pg_restore --single-transaction`。可通过 `PG_BINDIR` 指定 PostgreSQL 工具目录，也支持项目测试用的 pgserver。演练使用临时目录中的合成库和独立随机密钥，结束后清理，不接触业务数据库。

```bash
.venv/bin/python -m pytest -q checks/test_anchor.py
.venv/bin/python -m probes.restore_drill --postgres --output "$(mktemp -d)/restore.json"
```

[本机脱敏记录](../evidence/restore-drill.json)由[演练程序](../probes/restore_drill.py)生成。第一份快照含两份场景和一份签发记录。第二份快照增加了一项场景处理停止令和另一份场景的评测作业。两份备份均能按各自的历史回执验证，只有第二份满足最新回执。恢复到新库后核对迁移清单、停止令、作业、逐题记录，禁止调用考生，再重判原答卷。

| 后端 | 旧快照序号 | 最新序号 | 拒绝回退 | 保留停止令 | 重判 | 额外调用 |
|---|---:|---:|---|---|---:|---:|
| SQLite 3.53.1 | 3 | 8 | 是 | 是 | 7 | 0 |
| PostgreSQL 16.2 | 3 | 8 | 是 | 是 | 7 | 0 |

计时从恢复第二份快照开始，到校验和重判结束。未计入建集群、备份、网络传输、密钥获取和切流时间。单次同机小样本不能用于承诺 RTO、RPO、跨主机容灾或恢复吞吐量。

## 为已有的合成演示库生成见证

先按[运维说明](OPERATIONS.md)启动一次演示生成数据。以下例子只适用于默认本地 SQLite 演示租户，便于验证 CLI 行为。实际托管时，独立保管方应将公钥和每个租户的最新回执摘要登记在备份之外、受单独写权限保护的介质上。要持续保留对应回执，使用单写者或带前序摘要检查的原子更新，防止两次并行签发互相覆盖。

```bash
set -eu
umask 077
export DBE_DATABASE=.local/dbe.sqlite3
work=$(mktemp -d)
pub=$(.venv/bin/python -m dbe.anchor keygen --private "$work/witness.key" |
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["public_key"])')
first=$(.venv/bin/python -m dbe.anchor create --initial --tenant demo \
  --private "$work/witness.key" --public-key "$pub" --file "$work/first.json" |
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
latest=$(.venv/bin/python -m dbe.anchor create --tenant demo \
  --private "$work/witness.key" --public-key "$pub" --file "$work/latest.json" \
  --previous "$work/first.json" --previous-sha256 "$first" |
  .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["sha256"])')
.venv/bin/python -m dbe.anchor inspect --tenant demo --public-key "$pub" \
  --file "$work/latest.json" --sha256 "$latest"
.venv/bin/python -m dbe.anchor verify --tenant demo --public-key "$pub" \
  --file "$work/latest.json" --sha256 "$latest"
```

- `keygen` 写入一个仅所有者可读写的原始私钥文件，返回公钥。私钥、回执均只写新文件。命令行只传私钥路径。见证进程也需要读取数据库并验证 HMAC，适合在受控管理环境运行。不要把见证私钥交给 API 或考生进程。
- `create --initial` 仅用于首次登记。后续 `create` 必须给出上一份回执及库外记录的摘要。每次先核验上一份回执和当前数据库，再签发新回执并写入前序摘要。允许无新增事件时重复见证。工具无法自行阻止管理员重新初始化或复用旧的库外登记。
- `inspect` 只验文件、签名和租户，不连数据库，明确返回 `database_checked=false`。`verify` 还会在同一读取快照内每次取至多 512 条，核对从第 1 条开始的序号、前链、HMAC 和见证位置的链头，允许通过校验的新追加记录。空历史、链断裂、短于见证序号或同长度分叉都会失败。
- SQLite 使用 `DBE_DATABASE` 下的现有数据库及其 `.key`，或使用配置的 `DBE_SIGNING_KEY`。PostgreSQL 需要由运行环境注入数据库连接和对应主密钥。只在通过授权的管理环境处理。文件记录租户摘要、序号、链头、见证机时间、前序摘要及签名，仍需限制访问。时间没有第三方时间戳背书，租户摘要也不提供匿名性。

## 切流条件与剩余缺口

1. 恢复到隔离的新库，保持写入和执行器关闭。用库外的权威租户清单逐一执行 `verify`，使用每个租户的最新外部登记。仅从恢复库枚举租户可能漏掉整个已丢失的租户。任何非零退出都要保持隔离。出现回退时，应寻找更新的可用备份或补放受控日志，再重新核对。不要把旧回执重新登记为最新。
2. 另外核对停止令、业务表、迁移、签发和已完成报告，复核最后一次见证之后的授权撤回与删除记录。锚点只承诺审计历史前缀，不能证明未记录的操作、全部业务表或所有外部副本的状态。演练中的停止令核对使用独立保留的预期值。
3. 评估最后一次见证后的可接受数据损失，实测目标环境恢复和切换，核对在途作业与外部回执。当前工具未接入托管密钥、不可变存储、外部可信时钟或自动切流。若库外记录与数据库一起回退，单靠签名无法证明新鲜度。见证密钥轮换需要独立的登记交接和复核流程。

回归测试见 [checks/test_anchor.py](../checks/test_anchor.py)。它覆盖跨分页的链核对、签名或租户不符、错误摘要、旧快照、同长度分叉、见证点前后的错误记录和离线检查。
