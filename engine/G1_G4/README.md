# G1–G4 · SQLite 交易与记账核心

这里保留 G1–G4 原发行工程的源码、测试和冻结配置。来源为 `Gold_Stage8G_Core.zip`，每个文件的校验值见 [SOURCE.json](SOURCE.json)。原运行日志随[完整归档](https://github.com/Vincentddl/gold-investment-strategy/releases/tag/research-archive-20261207)保存。

| 内容 | 入口 |
| --- | --- |
| SQLite 账户、持仓、行情快照、订单、成交、净值与告警 | [original/core.py](original/core.py) |
| 原命令行入口与演示 | [original/run.py](original/run.py) · [original/demo.py](original/demo.py) |
| 原核心回归测试 | [original/test_core.py](original/test_core.py) |
| 版本冻结规则 | [original/frozen_reference.json](original/frozen_reference.json) |

这部分负责接收已计算的目标仓位，完成模拟成交和账本更新。趋势、波动率、央行因子和周度调度由 [G5–G6](../G5_G6/) 接入。G7 回放及纸面试运行沿用经过 Hotfix 的[执行核心](../G7_validation/inputs/Gold_Stage8G_Hotfix/core.py)，逐笔计算见[执行公式](../../docs/EXECUTION_SPEC.md)。

从仓库根目录运行原版测试。

```powershell
py -m unittest discover -s engine/G1_G4/original -p "test_*.py" -v
```

原版 Windows 复测为 19/20。备份用例的 SQLite 目标连接在用例清理前没有关闭，临时文件会被 Windows 占用。该问题已在 [G5–G6 原版](../G5_G6/original/core.py)修复，G7 使用的 Hotfix 也通过了备份用例。这里保留原始发布字节供审计。
