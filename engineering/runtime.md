# 考生运行协议

[适配器](../dbe/runtime.py)复用原仓库 [POSIX 有界标准流](../totem_bench/process_io.py)。[独立考生](../examples/sut/baselines.py)只依赖 Python 标准库。新增候选只能在注册的适配器入口接收经授权的公开对象。检测、参考、标签与其他答卷均无对应输入字段。

## 实现与运行方式

| 名称 | 处理方式 | 适用范围 |
|---|---|---|
| rule | 按来源版本折叠，处理证据、授权、有效期、冲突、等待回执、合计和出发时间 | 合成对照 |
| latest | 每字段采纳最后到达的可读内容，可错误处理建议和重发 | 简单对照 |
| keyword | 按问题词和字段名命中数选取一条材料 | 单文档检索对照 |
| 26 个独立故障 | 在规则考生中逐个启用单一分支 | 逐项见 [故障表](../examples/sut/baselines.py)和[独立触发用例](../checks/test_runtime.py) |
| subprocess | 启动隔离解释器，单次从标准输入读 JSON，标准输出返回一个 JSON | 仅可信单文件 Python |
| http | 向管理员配置的 IPv4 回环服务发起一次 POST | 仅本地服务 |

候选接受 reset(scenario_id, run_config)、observe(observations) 和 get_context(query, knowledge_as_of, valid_at, principal, budget)。引擎的 snapshot 模式按检查点重建，push 模式只推新增前缀，pull 模式通过有限只读视图提取公开材料。视图变化、授权撤销导致旧前缀收缩或时间回退时必须重置。状态对象只在同一次运行里复用。外部进程与 HTTP 当前使用快照。远端数据删除、外部缓存清除以及凭据隔离需要部署层另行验证。

启动本地服务和执行 HTTP 合成对照可以用两个终端。第一个终端中的服务只需要 examples/sut 目录及其上级包路径。若未设置 DBE_RECEIPTS，服务不会写回执。启用回执后仅保存调用标识、请求和答卷的 SHA-256，落盘确认后才返回成功。生产环境仍需认证回执来源。

```bash
DBE_RECEIPTS=/tmp/dbe-receipts.jsonl python -m examples.sut.server --port 9077
```

第二个终端运行以下代码。示例使用进程内临时签名密钥，只能用于本次演示。

```bash
export DBE_SUT_URL=http://127.0.0.1:9077/context
python - <<'PY'
import secrets
from dbe.engine import build, sign, run
from dbe.scenarios import dinner
key = secrets.token_bytes(32)
release = sign(build(dinner()), key)
for name in ("rule", "latest", "keyword", "miss_partial", "subprocess", "http"):
    result = run(release, name, key)
    print(name, sum(row["verdict"]["passed"] for row in result["rows"]), len(result["rows"]))
PY
python -m pytest -q checks/test_runtime.py checks/test_runtime_probes.py
```

外部服务接口为 HTTP POST /context，Content-Type 为 application/json。X-Invocation-Id 使用每次尝试唯一的非语义标识。请求包括 query、entity、fields、principal、recipient、purpose、knowledge_as_of、valid_at、observations 和 budget。返回示例仅展示单字段，必须提供所有请求字段，逐字段给出支撑它的最小证据组。

```json
{"fields":{"location":{"status":"known","value":"C","evidence":["e3"]}}}
```

DBE_SUT_SCRIPT 是管理员可选的单文件脚本路径。没有配置时使用随包的标准库考生。脚本只接收 UTF-8 JSON，禁止输出额外调试文本。API 调用者无权指定路径、命令和服务地址。

## 资源、重试与安全边界

- 超时按尝试计。子进程使用进程组和有界读写，HTTP 使用连接超时与截止时间。进程内仅在返回后检查，无法抢占任意 Python 代码。生产接入须使用专用执行节点。
- max_calls 是逻辑题的传输上限，包含重试。限流、服务暂不可用或拒绝连接才可按策略重试。已发请求超时、回执不明、格式错误均保留失败，不自动补交。每次尝试独立记账。服务端应另行做请求去重。
- max_tokens 使用 UTF-8 字节数除以四并逐方向向上取整，只是容量估计。max_bytes 独立限制输出。unit_cost 由可信调用方给出本地计价，默认零，没有模型账单。远端消耗未验证。
- Python 子进程在临时目录运行，使用干净环境、资源上限和禁用标准 socket 的审计钩子。工作目录与调用方分离。该方式不隔离整个宿主文件系统，不能用于运行恶意代码。HTTP 仅支持明确配置的 127.0.0.1 端口，禁用跳转和代理。没有部署跨主机的网络隔离或远端内存限制。
- 每次引擎运行逐题调用。并行调用方可共享 Capacity 实例限制进程内同时执行的数量，不能代替跨节点或跨租户配额。错误只回传分类码及捕获摘要，避免把原始异常和标准错误流传回控制台。
- 57 个运行与探针测试在本机通过，包括真实 HTTP 服务、失败重试、子进程超时与输出超限、敏感环境变量、禁网钩子、变更前缀不变性及 26 个具有通过对照的故障触发用例。它们是开发回归样本，不能当作独立真实缺陷样本。
