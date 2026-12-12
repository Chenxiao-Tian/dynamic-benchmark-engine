# Context Lab regression fixture

This directory contains the unchanged JavaScript engine and its 19 tests from [Context Lab at 22998af](https://github.com/Chenxiao-Tian/totem-benchmark/tree/22998af4c1a2ba11a9c1023db50686a0519b9e35/demos/context-lab). The full earlier web demo and its original design notes are available at that link. The standalone application in this repository uses the [v2 backend](../../dbe/) and [v2 frontend](../../web/).

From the repository root run `node --test demos/context-lab/tests/engine.test.cjs`. To reproduce the fixed-schedule comparison in memory, run `node probes/probe_legacy.cjs demos/context-lab/dist/engine.js`.
