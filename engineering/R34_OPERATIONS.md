# R3.4 单机联调与恢复手册

本配置只启动一个合成数据评审服务，入口为 `dbe.r34_service:app`。它没有真实商家发送通道。与 R3.3 的网络、账号、数据库和进程分离，默认只发布到宿主机的回环地址。单进程限流、一个本地卷和一把环境密钥适用于隔离联调。高可用、外部身份接入、密钥托管及异地容灾需要单独验收。

## 首次启动

在仓库根目录使用 Bash、Python 3.11+ 和支持 `up --wait` 的 Docker Compose v2。镜像构建需要拉取基础镜像及锁定依赖。下面从干净的 shell 开始，防止同名环境变量覆盖指定文件。首次配置生成一套独立的签名密钥及三个账号。再次启动沿用原文件，跳过生成步骤。

```bash
set -euo pipefail
umask 077
unset DBE_TOKENS DBE_RPM R34_DATABASE R34_SIGNING_KEY R34_IMAGE R34_HOST_PORT
export R34_ENV="$HOME/.config/dbe-r34/lab.env"
python3 - <<'PY'
import json, os, pathlib, secrets
path = pathlib.Path(os.environ["R34_ENV"])
path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
accounts = {secrets.token_hex(32): {"tenant": "lab", "role": role}
            for role in ("admin", "reviewer", "viewer")}
with path.open("x") as out:
    out.write("R34_SIGNING_KEY=" + secrets.token_hex(32) + "\n")
    out.write("DBE_TOKENS='" + json.dumps(accounts, separators=(",", ":")) + "'\n")
    out.write("DBE_RPM=120\n")
PY
```

每次启动先定义以下函数。配置文件保存在仓库外，限制为当前用户读写。账号映射中的键是 Bearer 凭据，每个值包含租户与角色。只通过受控方式分发对应账号。避免把环境文件、容器环境、展开后的 Compose 配置或密钥放入日志、工单及备份目录。可访问 Docker 管理接口者也能读取容器环境。

```bash
export R34_ENV="$HOME/.config/dbe-r34/lab.env"
r34_compose() {
  docker compose --env-file "$R34_ENV" -f compose.r34.yaml "$@"
}
r34_compose config --quiet
r34_compose build --pull review
r34_compose up -d --no-build --pull never --wait review
curl -fsS http://127.0.0.1:8034/healthz
curl -fsS http://127.0.0.1:8034/readyz
r34_compose ps
```

控制台入口为 [本机 R3.4](http://127.0.0.1:8034/r34)。点击「连接设置」，填入单个 reviewer 令牌并点击「连接」。省略 Bearer 前缀，勿将凭据附在 URL 里。以下检查从容器内部验证未授权请求被拒、管理员可以读取指标，不打印凭据。随后在控制台选择一条合成订单，记录订单标识、最近修订号、历史时间与动作。为检查幂等性，另保留一条请求的路径、请求体和 Idempotency-Key，不记录 Authorization。

```bash
r34_compose exec -T review python - <<'PY'
import json, os, urllib.error, urllib.request
url = "http://127.0.0.1:8034/metrics"
try:
    urllib.request.urlopen(url, timeout=5).close()
except urllib.error.HTTPError as err:
    assert err.code in (401, 403), err.code
else:
    raise RuntimeError("anonymous metrics access")
token = next(k for k,v in json.loads(os.environ["DBE_TOKENS"]).items() if v["role"]=="admin")
request = urllib.request.Request(url, headers={"Authorization": "Bearer "+token})
with urllib.request.urlopen(request, timeout=5) as result:
    assert result.status == 200 and result.read(1)
print("metrics checks passed")
PY
```

默认 SQLite 文件位于专有卷内的 `/var/lib/r34/review.sqlite3`。服务使用 UID/GID 10001，根文件系统只读，卷及临时目录可写。初次启动使用全新命名卷。若就绪失败，检查 `r34_compose logs --tail 60 review`、卷权限、磁盘余量和账号配置。请勿为修复权限而改为 root 运行。健康探针仅验证服务状态，不能证明历史数据仍可验签。

## SQLite 备份

升级前先暂停写入，等在途请求完成。下列命令使用 SQLite 在线备份接口，包含已提交的 WAL 内容。保留当前本地镜像的独立标签，记录镜像 ID 和备份摘要。备份与密钥应分开保管，备份目录需要加密存储及访问控制。若更换主机，还须单独保存对应镜像，例如通过 `docker image save` 导出。不要只复制活动数据库主文件。

```bash
set -euo pipefail
umask 077
stamp=$(date -u +%Y%m%d%H%M%S)
backup="$HOME/.local/state/dbe-r34/$stamp"
mkdir -p "$(dirname "$backup")"
mkdir "$backup"
image_id=$(docker inspect --format '{{.Image}}' "$(r34_compose ps -q review)")
docker image tag "$image_id" "dbe-r34:restore-$stamp"
printf '%s\n' "$image_id" > "$backup/image.id"
r34_compose exec -T review python - > "$backup/snapshot.part" <<'PY'
import os, pathlib, shutil, sqlite3, sys, tempfile
db = os.environ["R34_DATABASE"]
if db != "/var/lib/r34/review.sqlite3":
    raise SystemExit("default SQLite deployment required")
with tempfile.TemporaryDirectory(dir="/var/lib/r34") as tmp:
    path = pathlib.Path(tmp) / "snapshot"
    src = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
    dst = sqlite3.connect(path)
    src.backup(dst)
    assert dst.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    dst.execute("SELECT 1 FROM r34_heads LIMIT 1")
    dst.close()
    src.close()
    with path.open("rb") as file:
        shutil.copyfileobj(file, sys.stdout.buffer)
PY
test -s "$backup/snapshot.part"
mv "$backup/snapshot.part" "$backup/snapshot.sqlite3"
(cd "$backup" && sha256sum snapshot.sqlite3 image.id > SHA256SUMS)
```

`R34_SIGNING_KEY` 至少 32 个字符，与任何账号凭据独立。它参与账本数据保护，恢复时需要相应版本的原密钥。勿直接覆盖旧密钥。摘要文件只用于检查副本是否损坏，可信审计基线需要另外保存。

## 在新卷恢复并演练

沿用以上变量，或把 `stamp` 设置为目标备份目录名。使用单独的 Compose 项目、未占用的 18034 端口及全新卷。下面的导入会拒绝已有数据库的目标。启动前先验证备份和镜像身份，可防止误用本机新构建的默认镜像。

```bash
set -euo pipefail
backup="$HOME/.local/state/dbe-r34/$stamp"
(cd "$backup" && sha256sum -c SHA256SUMS)
restore="dbe-r34:restore-$stamp"
test "$(docker image inspect --format '{{.Id}}' "$restore")" = "$(cat "$backup/image.id")"
drill="r34-restore-$stamp"
r34_drill() {
  R34_HOST_PORT=18034 R34_IMAGE="$restore" r34_compose -p "$drill" "$@"
}
r34_drill run --rm -T --no-deps --pull never review python -c '
import os, pathlib, shutil, sqlite3, sys
path = pathlib.Path(os.environ["R34_DATABASE"])
if str(path) != "/var/lib/r34/review.sqlite3" or any(path.parent.glob("review.sqlite3*")):
    raise SystemExit("a fresh SQLite volume is required")
tmp = path.with_name("review.sqlite3.import")
with tmp.open("xb") as out:
    shutil.copyfileobj(sys.stdin.buffer, out)
db = sqlite3.connect(tmp)
assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
db.execute("SELECT 1 FROM r34_heads LIMIT 1")
db.close()
tmp.rename(path)
' < "$backup/snapshot.sqlite3"
r34_drill up -d --no-build --pull never --wait review
curl -fsS http://127.0.0.1:18034/readyz
```

1. 在恢复实例查看之前记录的订单和历史。比对修订号和独立保存的历史时间与动作，确认可成功读取历史内容。复用原请求及相同幂等键，检查没有新增修订。新建另一条合成订单，验证写入后重启仍可读。
2. 恢复期间冻结原实例的写入，或保持演练副本隔离。真实回退前还要核对快照之后的授权、撤回和订单变更。缺失记录无法核实时保持停写，禁止直接恢复旧授权。
3. 演练完成使用 `r34_drill down` 停止副本，保留卷待复核。记录备份时间、恢复耗时、最后可读修订、差异和操作人。重复演练应选新的项目名。

## 升级、回滚及数据库边界

- 升级时保留旧标签与备份，先在隔离副本试跑新镜像，执行权限、历史和幂等核对。通过后再停写并对主项目升级。不要在同一 SQLite 卷并行运行两个实例。
- 需要回滚时执行 `r34_compose stop review`，保留失败现场。回到升级前的配置和对应密钥，用上面的恢复流程创建新副本。核对增量并确认原端口空闲后，将 `r34_drill` 函数中的端口改为 8034，再执行 `r34_drill up -d --no-build --pull never --wait review`。后续操作跟踪新的项目名和卷。避免对原卷执行降级迁移或 `down -v`。
- 如需停止 R3.4 联调，可用 `r34_compose down` 保留原卷。R3.3 服务独立使用其自身配置，禁止复制授权或在途计划到另一个引擎。
- PostgreSQL 模式仅通过受控环境为 `R34_DATABASE` 提供专用 DSN。此 Compose 文件不创建数据库或凭据。请分配独立库并核对建表权限。备份使用与数据库版本匹配的 `pg_dump -Fc`，用 `pg_restore --exit-on-error` 导入新的空库。演练须切换到新 DSN，单改 Compose 项目名无法隔离外部数据库。以上 SQLite 命令不适用于该模式。

以上为操作步骤。发布时应单独记录镜像构建、启动、恢复和故障演练的实测范围。
