# ZONE-PARITY-REPORT — 非主板专区同等待遇轮（2026-12-02 夜）

基线：278322b（专区轮）。本轮四件事：①专区盘中快照 ②缠论精算全量
③专区改名「非主板专区」④侧边一键刷新全站；另加用户追加的
⑤空壳/次新「跳过」分类修复。未触发任何 Actions；未动仓库改名；
未动美股仓库。主板既有产物结构与构成不变（唯一例外是用户点名的
chan_precision 全量扩展，以及 stats/xindex 的附加计数键）。

## 一、改动清单

### 1. 专区盘中快照（tools/build_intraday.py）
- 新增专区快照全套：`load_zone_entries`（从站点 xindex.json 读专区
  名单 {c,s,bd}）、`build_zone_snapshot`（腾讯批量行情拉全专区，
  封单簿/封单骤减·开板异动逻辑与主板同一套）、`assemble_zone_snapshot`
  （纯组装，与 intraday.json 同构的 breadth/limit_up/limit_down/
  top_gainers/top_losers/top_amount/top_turnover/seal_top/seal_book/
  order_alerts，另加 `universe:"expansion"`、分板块 `boards` 拆分、
  `caliber` 口径字符串）。
- 涨跌停阈值按板块：创业板/科创板 ±20%（其 ST 亦 ±20%，板块规则
  优先）、主板段 ST ±5%、其余 ±10%（均按主板同一 -0.3 判定口径）。
- 产物写站点根 `xintraday.json`（与 intraday.json 并列；主板
  intraday.json 结构与口径一字未动）。
- `refresh_zone()` 接入 build_intraday.main()：主快照之后顺带刷新
  专区快照 + 专区 tf 分时（覆盖 = 专区综合 Top50 ∪ 专区成交额
  Top50，与主板 tf 覆盖规则同构，写同一 tf/ 目录）。专区刷新失败
  只告警、绝不拖垮主快照（try/except 隔离）。
- 防垃圾下限按比例定：解析数 < 池子一半才放弃生成（原绝对下限
  100 只会让小池永远生成不了快照；生产 2281 只时门槛为 1140 只，
  与原 1000 只同量级）。
- 日构建（build_site.py）同步接上：收盘快照段在写完主板
  intraday.json 后，用同一函数生成专区收盘 xintraday.json；实时
  快照失败走 fallback 时，用 xindex 行组装专区收盘快照兜底。
- 工作流零改动：两个 intraday-snapshot 工作流本来就整站下载/回传，
  xindex.json 在基底里、xintraday.json 随站发布；日构建产物同理。

### 2. 缠论精算全量（tools/build_site.py）
- 主板：删去「评分 Top100」门槛——凡是写出详情的股票一律计算
  chan_precision 并写入详情（stats.chan_precision_stocks 仍为其中
  available 的只数）。
- 专区：xindex 写完后对全部专区详情同样计算并回写 data/x/ 详情
  （stats 新增 chan_precision_x_stocks）。专区不再有任何 Top 名单
  式的区别待遇。

### 3. 专区改名（tools/site_index_template.html，仅用户可见文案）
- 首页专区标题「非主板专区」，副标「创业板 / 科创板 / ST · 与主板
  同套分析，单独成榜。」（保留只数/日期/ST 判定说明）；页脚、
  搜索无结果提示、页首计数文案同步。内部标识、data/x/ 路径、
  xindex.json 文件名一律未动。

### 4. 侧边一键刷新全站（tools/site_index_template.html）
- 右侧中部悬浮竖排按钮「刷新数据」（深色底+金字，与站点风格一
  致；不整页刷新、不切换视图）。
- 统一 `refreshAll()`：置 cache-bust 令牌（包裹 window.fetch，
  刷新期间相对数据请求统一加 `?v=` 参数）→ 重拉 index.json
  （loadMainIndex，由原 init 抽成函数，启动路径行为不变）→ 并行
  重拉 market/indices/sector_signals/categories/boards/lhb/
  xindex/etf/lhb 整版/intraday+xintraday → strategies（复位
  loaded 标记后重拉）→ 若正停在详情页，重拉当前个股详情
  （含 tf 分时）或 ETF 详情 → 全部沿用各区块既有 loader/渲染
  函数重渲染。滚动位置保存并恢复；专区选项卡（XTAB）、龙虎榜
  筛选等状态变量不动。
- 按钮状态反馈：点击变「刷新中…」，完成变「已刷新 HH:MM」。
- 文案如实：只写「刷新数据」，不写「实时」——刷新取的是最新已
  发布数据，各数据本身的更新节奏（盘中快照约数分钟一轮、日构
  建每日）不变。

### 5. 空壳/次新「跳过」分类（tools/build_site.py + app/data.py）
- 背景：构建 #4 的 9 只「失败」里 8 只是有代码但从未上市交易的
  空壳（IPO 终止/撤回，腾讯日线 0 根），1 只是次新股 001381
  皇冠新材（日线 22 根，不足引擎最低 30 根）。这类不是失败。
- build_site 新增 `_classify_skip`：`_process_one` 的异常若为
  get_bars 的「数据不足（N 根）」——N=0 归 `skip:no_data`
  （无交易数据），0<N<30 归 `skip:short_history`（次新历史不足）。
  主板与专区两个处理循环都分列：日志打 `[skip]` 而非 `[warn] 失败`；
  统计分开列——index.stats 新增 `skipped_no_data` /
  `skipped_short_history`（代码列表），xindex 同名两键，
  index.expansion 新增 `skipped` 计数。成功口径未动。
- app/data.py 硬化（分类能成立的前提）：新浪兜底源对空壳返回空
  响应时，akshare 库内部会抛 KeyError('date')，原样冒泡会把空壳
  误报成普通失败。现 `_akshare_kline` 对空响应/KeyError 归一化
  返回带列名的 0 根空表，由 get_bars 统一抛「数据不足（0 根）」。
  对正常股票无影响（新浪有数据时路径不变）。

## 二、验证证据（2026-12-02 夜，本机子集/函数级）

静态：`py_compile`（build_site / build_intraday / app.data）通过；
模板脚本抽出后 `node --check` 通过。

**缠论全量**：子集构建 --limit 120（主板 120 只 + 强制专区 3 只，
4 进程）——主板 120/120 只详情全部带 chan_precision 字段
（stats.chan_precision_stocks=111 为其中 available 只数）；排名
第 105 名与**最低分第 120 名（综合 22 分）详情 chan_precision
available=True**——Top100 门槛确已去除。专区驱动构建（3 只）：
3/3 详情带 chan_precision 且 available=True，stats.
chan_precision_x_stocks=3；日志「专区缠论精算完成：全量 3 只中
3 只可用」。

**专区盘中快照**：函数级实测——今晚实时枚举专区 2250 只
（创业板 1365 / 科创板 575 / ST 310；枚举数随当日行情完整度
浮动，ZONE-REPORT 时为 2281），`build_zone_snapshot` 全量解析
2250 只、涨停 22 / 跌停 6，耗时 6.7s，分板块拆分与 bd 标签断言
全过；`_zone_limit_pct` 单元断言（300750→19.7、688981→19.7、
600079→4.7、301 段 ST→19.7 等）全过。盘中脚本端到端：对驱动
构建站点跑 `tools/build_intraday.py --out` ——xintraday.json
真实生成（universe=expansion、breadth、boards 拆分、caliber
齐全），专区 tf 随盘中通道刷新 3/3；主板 intraday.json/etf/tf
照常刷新，未受影响。

**改名 + 前端可读（jsdom，组装验证站 = 120 主板构建 + 驱动构建
专区产物，同版模板）**：parity 测试 9/9 PASS——首页标题=
非主板专区、副标含「与主板同套分析，单独成榜」、旧标题消失；
盘中页含「非主板专区 · 盘中快照」段、板块标签卡片、口径说明；
专区详情（300750）含缠论精算区块且分时框真实加载；主板低排名
股（sz000301）详情含缠论精算区块。

**一键刷新（jsdom）**：17/17 PASS——按钮存在且初始文案「刷新
数据」；点击后 index/market/xindex/indices/sector_signals/
categories/boards/lhb/intraday/xintraday/etf/strategies 共 12 个
数据文件全部发起带 `v=` cache-bust 的重新请求；用覆盖数据
（情绪阶段哨兵词、专区只数哨兵 9999）验证首页情绪面板与专区
只数确实重渲染为新值；按钮终态「已刷新 HH:MM」。

**跳过分类**：`_classify_skip` 单元 5/5；`_process_one` 端到端
3/3——sz000991→skip:no_data、sz001381→skip:short_history、
sz000001→正常出详情。主循环端到端（驱动构建，名单
000991/001381/000001）：日志两条 `[skip]` 分列打印；index.json
stats 实测 ok=1、failed=[]、skipped_no_data=['sz000991']、
skipped_short_history=['sz001381']。专区循环为同一分类代码
（驱动构建日志格式含「失败 0，跳过 0」计数）；注：父任务建议的
--codes 验法对这两只主板代码走不通——专区枚举按设计排除主板
代码，故主板侧改用名单驱动构建验证，结论等价。

**主板同构**：新构建（120 只）与 278322b 基线构建（前 8 只）
逐只对比——详情键集完全一致；核心计算字段（评分/形态/理论/
指标/关键位/共振/决策）一致；chan_precision 实质内容一致，
仅 compute_s/elapsed_s 计时值不同。本班构建恰逢 qt.gtimg.cn
中断窗口，两处环境性差异如实记录：详情 name 字段回退为代码
本身（名称源不可达）、资金证据少一条「换手率（腾讯快照）」
行——均为数据源不可达时的既有降级行为，非代码回归（基线
构建与 Actions 环境名称/换手均正常）。

**本机环境说明**：今晚后半夜本机 urllib 出口对 qt.gtimg.cn
不可用（requests 路径正常，22:40 前 urllib 枚举还成功过），
两班子集构建的专区枚举因此为 0；专区端到端改用驱动脚本验证
（仅把名称枚举的传输层换成 requests 版，同源腾讯行情、同
「名称非空且昨收>0」口径），其余全部走真实管线。生产构建在
GitHub Actions 出口运行，不受本机此问题影响，但专区全量枚举
在 Actions 上的表现要等首次专区全量构建才能实证。

## 三、运行时长评估（如实）

- 专区快照一轮（行情拉取+组装）：全量 2250 只实测 6.7s。
  专区 tf 刷新：单只均 1.77s（20 只抽样，12 并发墙钟 35.4s）；
  覆盖约 ≤100 只 → 每轮再加约 15–30s 墙钟。即盘中一轮总增量
  约 +25–40s（主板一轮本地实测：快照主体 100–232s，含新闻/
  情绪/板块资金等全套）。5407 只总池对快照节奏无实质压力。
- tf 抽样注记：20 只中 minute 档 20/20、m5/m15/m30/m60 仅 5/20
  （晚间 ifzq mkline 入口疑似限流；与主板同一取数函数，非专区
  特有问题，未在本轮处理）。
- **缠论精算（本轮最大成本）**：单只纯计算实测均 14.59s
  （6 只跨板块样本，min 12.37 / max 17.65s）。子集构建实测
  墙钟：120 只 / 299s（4 进程）= 2.49s/只 → 全量 5407 只外推
  约 **224 分钟**；按单只耗时÷进程数线性估算约 **329 分钟**。
  两种口径都意味着：仅缠论一步就可能吃掉日构建工作流 330
  分钟自设上限的大半乃至全部，叠加其余步骤（参考：历史全量
  构建总时长约 2.3–2.5h，含原 Top100 缠论）后，**首次带专区
  的全量构建大概率超时**。按用户指示不缩减范围；部署前需要
  一个决定（拆分并行作业 / 提高进程数 / 分片续跑），本报告
  只呈报数字。

## 四、改完后主板 / 专区差异清单（现行状态，宁多勿漏）

已消除：专区无盘中快照 → 有（xintraday.json + 盘中 tf 刷新）；
缠论精算只有主板 Top100 → 主板与专区全量每只都有。

仍存在（多为设计性隔离或全站共用，非专区独有缺陷）：
1. 专区快照不含 indices/市场情绪/新闻流/行业资金四段——这些
   是全市场级产物，只在主板 intraday.json 里（专区快照含
   breadth/涨跌停榜/封单榜/盘口异动/成交额·换手·涨幅榜 +
   分板块拆分，主板快照无分板块拆分，属各自口径）。
2. 个股新闻深度不同：主板评分 Top150，专区评分 Top50
   （EXP_NEWS_TOP_N，既有口径，本轮未改）。
3. 专区股票不进主板分类榜/单项榜/策略库命中名单/龙虎榜首页
   区块（隔离设计）；专区自己的榜在 xindex（综合 Top50 +
   三分榜 Top50）。龙虎榜整版页含专区股票且有主板标记区分
   （既有行为）。
4. 「昨日对比」（changes）只覆盖主板 Top100，专区无此段
   （既有口径）。
5. ETF 专栏为全市场共用一栏，不按板块拆分（对所有股票一视
   同仁）。
6. 专区详情比主板多 board/board_label/bd 标签字段（隔离所需，
   非功能差异）。
7. 未实证项：首次专区全量构建在 GitHub Actions 上的总时长
   （见第三节超时风险）；专区全量枚举在 Actions 出口的完整
   度；iOS 真机上专区盘中段与侧边刷新按钮的实际观感（仅
   jsdom 验证）；盘中工作流的产物护栏只数主板 data/*.json
   数量，xintraday.json 随站同行但无专门断言。
