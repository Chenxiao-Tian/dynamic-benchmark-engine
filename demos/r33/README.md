# Totem 商家工作台 R3.3

[场景回放](https://totem-context-r33.ct3471.chatgpt.site/) · [组合选卷](https://totem-context-r33.ct3471.chatgpt.site/?page=lab) · [验收结果](https://totem-context-r33.ct3471.chatgpt.site/?page=review)

五个场景使用合成数据。试试「健身」的三种变化。事实更正只替换时长，目标切换会重新决定必需项，最后勾选复核前撤权可检查零交付。组合选卷是单独的实验。保持预算为 4，联合加分从 6 调为 0 时可观察字段之间的取舍。公开站默认选择动态单卷，使用预计算结果。目标权重没有经过真实用户校准。

### 本地体验

在仓库根目录执行以下命令。浏览器打开 http://127.0.0.1:8088/ 。用户视图单独加载纯结果数据，所有合成资料都可公开读取。不要放入真实用户数据。

```bash
python3 -m http.server 8088 --bind 127.0.0.1 --directory demos/r33/dist
```

### 重建 360 组回放

在仓库根目录使用 Python 3.12、GNU Make 和 Node.js 22 以上版本。重新生成的公开数据与发布快照按字节核对，不必运行外部服务。用户视图由公开的字段列表生成，只呈现服务结果或停止原因。

```bash
set -eu
make setup
mkdir -p .local
d=$(mktemp -d .local/replay-XXXXXX)
.venv/bin/python -m probes.r32_showcase --out "$d/scenarios.html"
.venv/bin/python -m probes.r33_dual > "$d/dual.json"
.venv/bin/python demos/r33/export.py "$d/scenarios.html" "$d/dual.json" "$d/public"
cmp "$d/public/scenario.json" demos/r33/dist/scenario.json
cmp "$d/public/lab.json" demos/r33/dist/lab.json
(cd demos/r33 && node verify.mjs)
```

### 测试范围

- 场景回放沿用 R3.2 的导出工具，运行的是 R3.3 代码。每个场景有六类事件、两档出卷上限和两种复核条件，共 120 组。不同出卷上限只限定数量，不能保证一定产生 50 份试卷。
- 组合选卷使用六个核验预算、四个联合加分和两种复核条件，五场景共 240 组。100 组预览，100 组撤权，40 组预算不足。交互分解求出的最优值针对预设目标。
- 验收结果中的 360 个候选池是另一项固定评测。最后 70 条语言首测与上述回放分开记录，严格通过 46 条，错误输出 5 条。题目公开后仅作为开发回归使用。
- 原始实验跨版本重放依赖单独保存的基线快照。此分支包含本版实现、合成题、页面用数据、配对统计及本版本地检查。私有交付包、原始业务指示和本机日志不随代码发布。
- 公开分支沿用上游自动化流程。扩展试点检查可用 `make pilot-check pilot-roundtrip pilot-postgres pilot-load pilot-eval pilot-wheel` 手动运行，需安装对应依赖。未发布真实业务后台。

界面字体 Outfit 随附 [SIL Open Font License](dist/OFL.txt)。
