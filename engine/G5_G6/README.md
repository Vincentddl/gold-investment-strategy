# G5–G6 · 冻结信号与纸面执行集成

这里保留 G5–G6 原发行工程。来源为 `Gold_Stage8G56.zip`，逐文件校验值见 [SOURCE.json](SOURCE.json)。

| 内容 | 入口 |
| --- | --- |
| G5 趋势、波动率、央行门控、两周确认与分支 | [original/integration.py](original/integration.py) |
| G6 行情输入、纸面下单、结算、周报和备份 | [original/pipeline.py](original/pipeline.py) |
| 原集成说明和冻结参数 | [original/README_G56.md](original/README_G56.md) · [original/frozen_reference.json](original/frozen_reference.json) |
| 原集成测试 | [original/test_integration.py](original/test_integration.py) |

原版代码可独立检查。实际 G7 验收使用后来带缓存修复的 [G56 Hotfix](../G7_validation/inputs/Gold_Stage8G_Hotfix/)，CNY 前向试运行还使用 [G7.7](../G7_7/) 的正式日历和行情时点审核。完整计算顺序见 [v3.0-beta 执行公式](../../docs/EXECUTION_SPEC.md)。

从仓库根目录运行原版测试。

```powershell
py -m unittest discover -s engine/G5_G6/original -p "test_*.py" -v
```
