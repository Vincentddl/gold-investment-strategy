# 早期历史源码归档与溯源（`archive/`）

本目录用于保存从第 1 轮到第 8 轮研究过程中产出的原始历史代码与策略旧版，仅供追溯与复现参考；当前执行请以根目录 [STRATEGY.md](../STRATEGY.md) 及 [`engine/`](../engine/) 为准。

- [`provenance.json`](provenance.json)：各原始追回 ZIP 的 SHA-256 哈希与收录成员清单。
- [`legacy/`](legacy/)：按阶段提取的历轮研究源码与说明：
  - `strategy_v2/`、`strategy_v3_beta/`：策略技能包旧版与冻结版原件
  - `stage1/`、`stage3/`、`stage4A/`、`stage5_factors/`、`stage5ABC/`、`stage5D/`、`stage6/`：第 1—6 轮历史回测脚本
  - `stage8AB/`、`stage8CDE/`、`stage8F/`、`stage8F_robustness/`、`stage8G_core/`：第 8 轮审计、真实 ETF 回测、成本稳健性与核心原件
