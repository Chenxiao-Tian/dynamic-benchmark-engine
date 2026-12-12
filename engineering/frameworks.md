# 外围框架替换试验

这三组开发试验保持原生检测、裁定与判分规则。合成样本只能用于检查适配器的行为。接入前需核实版本、许可证、边界测试、失败回执与新增维护工作。当前保留原生默认路径。检查清单、生成逻辑和模型服务均未获得控制面凭据。

## Inspect AI

[独立试验](../probes/inspect_bridge.py)和[逐条记录](../evidence/inspect.json)使用 Inspect AI 0.3.297。保留一条合成时序链的七个检查点。原生和 Inspect 各发出七次本地 HTTP 调用。冻结答卷重判没有额外 HTTP 调用，字段判定、错误和尝试摘要差异为零。控制与处理组共用判分规则，不能据此认定规则本身正确。[依赖决策](DECISIONS.md)另列源码与许可证。

## Meta ARE 时钟

[固定版本](https://github.com/facebookresearch/meta-agents-research-environments/tree/e51adc1c22a5fd3a1f047292fe13b4024f28dfbe)的 [TimeManager](https://github.com/facebookresearch/meta-agents-research-environments/blob/e51adc1c22a5fd3a1f047292fe13b4024f28dfbe/are/simulation/time_manager.py) 和 [PriorityQueue](https://github.com/facebookresearch/meta-agents-research-environments/blob/e51adc1c22a5fd3a1f047292fe13b4024f28dfbe/are/simulation/priority_queue.py) 只依赖标准库。上游仓库声明 MIT。本地包索引在本轮没有对应源码版本 1.3.0 的 wheel。替代办法是在独立解释器中核对两个源码文件的 SHA-256，只加载这两处经检查的模块。未运行 ARE 整套环境、代理和评测器，交付包不包含上游代码。重新分发上游代码前应随附版权和许可声明。

使用同一短暂更正剧本，控制组按可见时间和投递序号排序，处理组由 ARE 暂停时钟、推进偏移量并消费优先队列。子进程只接收投递别名与时间。检测器每次只能获取已到期的前缀。每个时刻对照授权视图摘要、有效顺序、可见到检测的延迟、按时查询及漏掉的窗口。迟到的调度不补算成功。

| 时钟步长 | 授权视图检查数 | 原生与 ARE 差异 | 更正检测延迟 | 处理中间窗口 |
|---|---:|---:|---:|---|
| 60 秒 | 36 | 0 | 0 秒 | 两组都于 09:23 得到 C |
| 300 秒 | 8 | 0 | 180 秒 | 两组都记为 missed_window |

单轮观察中，预热公共导入后，细粒度原生和 ARE 分别约 10 和 50 毫秒，粗粒度约 2 和 49 毫秒，ARE 计入独立解释器启动。子进程峰值约 24 MiB。两种时钟均受步长影响。没有证据表明换时钟可以提升覆盖，本轮保留内部调度。该探针仅在本地用规则适配器做投递对照，没有签发正式试卷。实际服务延迟、并发、重试与线上窗口命中率需要另测。

## EnvScaler 数据入口

核查[生成协议](https://github.com/RUC-NLPIR/EnvScaler/blob/7ab81e557c5992d62d4533e81bfec3d2ca0ae24b/scen_generator/README.md)和[仓库内的合成 RL 场景](https://github.com/RUC-NLPIR/EnvScaler/tree/7ab81e557c5992d62d4533e81bfec3d2ca0ae24b/interact_with_env/envscaler_env/data)。项目代码为 MIT，未假设数据集另行分发和商业授权。原文与第三方函数均未打包。未执行生成脚本、模型或同源检查函数。

在 2,550 条合成元数据中，选取全部 50 条报销类记录，经严格字段检查后全部进入待审队列。任务文字仅计算指纹，644 项检查函数统一剥离。选取按键排序的前两笔金额，转换为整数分。保留同一修订增量、事件时间、重复投递和预算，分别注入 50 组人工初值与 50 组来源初值。两组各生成并通过开发验证 400 道题。按能力和受影响字段去重后，两组均为事实建立和增量更新两项，新增组合为零。金额变化不记作新能力。本轮只对输入格式与可达性做检查，未执行外部任务描述，未做等成本盲审，也没有将待审候选发布为评测数据。

单轮数据导入约 602 毫秒，人工与来源两组制卷分别约 305 和 281 毫秒。父进程读入完整 JSON 的 Linux 峰值约 262 MiB。没有重复采样或系统级负载校准。扩展到其他业务类型需要编写字段映射、独立规则和对照用例。真实生成成本、人工时长及质量提升均未测量。当前决策为保留可选的数据探针，推迟将生成器接入制卷路径。

## 复现

在本项目根目录安装本地运行依赖后执行。两次只读克隆在仓库之外，首次需要互联网。脚本只接受已核对哈希的上游文件。若提交发生变化，先审阅代码再更新适配器。机器可读输出含程序及样本摘要、各配对差异、耗时和资源数据，见[本轮记录](../evidence/clock-and-intake.json)。

```bash
git clone https://github.com/facebookresearch/meta-agents-research-environments.git ../are-readonly
git -C ../are-readonly switch --detach e51adc1c22a5fd3a1f047292fe13b4024f28dfbe
git clone https://github.com/RUC-NLPIR/EnvScaler.git ../envscaler-readonly
git -C ../envscaler-readonly switch --detach 7ab81e557c5992d62d4533e81bfec3d2ca0ae24b
python -m venv ../are-clock
python -m probes.clock --are ../are-readonly --clock-python ../are-clock/bin/python \
  --envscaler ../envscaler-readonly --out /tmp/clock-and-intake.json
python -m pytest -q checks/test_runtime_probes.py
```

无网时最后一条仍可检查重复键、结构、分值精度、代码隔离、源码变更拒绝及原生时钟的迟到处理。只运行离线测试不构成第三方框架复验。
