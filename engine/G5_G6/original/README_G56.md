# 第八轮 G5–G6 集成工程（研究预览）
继承 G1–G4 core.py、原测试、冻结参数及 SKILL。core.py 仅修复 backup 连接关闭。原任务和原数据库不修改。新建数据库，不迁移前向状态。GLOBAL 与 CNY 独立账户各五个。GLOBAL 使用美元趋势、历史时点可得 FX 的人民币波动率；估值/成交需要另行核验的 SYN_CNY 价格，不能把 FRED 事后汇率当成交时可知数据。GLOBAL 连续数量以 1e-8 近似、现金分位舍入，尚未证明与历史连续引擎等价。CNY 采用 100 份、万2.5最低5元、0.05%滑点、3个百分点缓冲的研究假设，零现金收益；不代表券商实收。月度候选未接入。初次信号 u=0，次周确认；周度状态不可变；缺周不计为连续确认。CB 采用外部核验的四季度比率及可用时间，150日有效，至少8个先前季度；缺失降级。没有独立验证 WGC 全部历史版本和季度连续性。

## Windows 验证
```
py -m unittest -v test_core test_integration
py pipeline.py --db storage/replay.db --replay-at 2026-12-07T00:00:00Z setup --branch CNY
py pipeline.py --db storage/replay.db --replay-at 2026-12-12T12:00:00Z report
```
不要用回放库当作真实前向库。生产时钟默认 UTC；weekly 仅允许周六 UTC，须在下一交易收盘前运行。程序不自动安装或注册任何定时任务。无真实券商接口。

## 下载与隔离
```
py -m pip install akshare
py pipeline.py --db storage/paper.db fetch --output quarantine
```
国际黄金下载需 Node.js/npx。下载器保存独立时间戳目录、错误和文件 SHA256，**不自动导入**。本环境 DNS 失败，未端到端验证在线下载。FRED H10 周度公布，不能假定每日历史汇率当天可用。参考 https://www.federalreserve.gov/feeds/H10.html 。

## 核验输入与执行
`pipeline.py --db storage/paper.db ingest --input verified.json` 接收 JSON，结构见 example_verified.json（纯模拟样例，不能作为真实输入）。`verified` 与 `provenance` 是调用者声明，并非程序认证；calendar 必须覆盖所有实际会话及未来成交日，精确 UTC offset，含节假日与早收盘。每条 quote 必须有 asset,close_at,available_at,price,source；CB 每条 period,available,ratio,source。时间须真实可用，不能把最新数据回填为历史实盘快照。原始文件转为该格式尚需人工核验或后续适配；没有可靠交易日历在线服务或 WGC 自动下载。历史 FX 窗口需要逐时点可用记录，缺失则停止。严禁用测试夹具初始化真实账户。
```
py pipeline.py --db storage/paper.db setup --branch CNY
py pipeline.py --db storage/paper.db weekly --branch CNY
py pipeline.py --db storage/paper.db settle --input session.json
py pipeline.py --db storage/paper.db expire
py pipeline.py --db storage/paper.db report --output weekly.json
py pipeline.py --db storage/paper.db backup --output backup.db
```
settle JSON: asset,close_at,snapshot（核验后数据库快照ID）。过期订单终止，不追价。先处理成交再估值；异常未解决时估值可能中断。报告为 JSON，包含最近信号、账户净值、回撤、订单状态和最近告警；尚非完整风险/宏观周期报告。仅建议当前时点报告，不支持严格历史 as-of 报告（旧核心 nav 无独立写入时间）。运行顺序由操作者控制；不允许混用回放和真实时钟。旧 run.py 保留用于兼容测试，不可绕过 pipeline 操作同一正式数据库。

## 局限与 G7
日历由外部核验输入，并非自动官方日历；未实现逐日无人值守调度、完整快照审批签名、现金利息/分红、历史账本重建、缺失数据后重跑与多周未成交状态核对。确认状态按生成的目标推进而非实际成交；长休市导致同一成交日冲突会回滚，需人工处理。估值及执行使用收盘价模拟，并非真实成交。历史因子检查仅用上传 Au99.99 的末端窗口做离线数值对照，非前向信号。G7 必须进行历史回放与逐日对账、时钟和数据源审计后才能认定完整系统通过验收。没有变更第七轮自动任务。
