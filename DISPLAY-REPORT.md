# 指标台面整理轮报告（DISPLAY）

日期：2026-12-03 ｜ 基线 HEAD：05af798 ｜ 原则（用户 2026-12-03 01:20 亲定）：
**评分后台维度多多益善、一个不删；展示给用户的指标只留看得懂的主流集。**

## ⚠️ 先说清一处任务内张力（评分「零回归」的口径）

任务第 2 条要求六个新指标「参与指标状态/评分」，第 3 条要求「评分结果与
改前一致」。两者字面不可兼得：新指标进入技术分均值，技术分必然微动。
本轮按用户原则（评分维度多多益善）执行第 2 条，并把第 3 条落实为可证伪的
严格版本——**台面过滤本身零影响、老指标逐项零变化、分数变动 100% 可归因
于六个新指标**，证据见下方「评分回归对账」。若要综合分与改前逐点相同，
只能把六新指标排除在技术分之外，与第 2 条直接冲突，故未那样做。

## 做了什么

### 1. 台面保留集 + 一句人话（app/indicators.py 新增 DISPLAY_INDICATORS）
台面顺序（22 项）：MACD、EXPMA、BBI多空指数、DMA平行线差、TRIX三重平滑、
布林带BOLL、SAR抛物线、DMI方向、KDJ、RSI、CCI、威廉WR、ROC变动率、MOM动量、
CR能量、ATR真实波幅、OBV能量潮、VR量能指标、量比、换手率、BIAS乖离率、
神奇九转。每项配一句口语说明（如 KDJ「看短期买卖热度，高位超买、低位
超卖」），详情页每项下方渲染该说明。

- 个股/专区详情：22 项（含换手率状态，见下）；指数/ETF 详情：21 项
  （指数无换手概念；ETF 无逐日换手序列，其详情页头部仍有当日换手率数值）。
- 换手率状态：注册表日线无换手列，故由建站端在 `_process_one` 用筹码模块
  换手序列（与 csrc 同一 `_turnover_series` 口径）算「今日换手 vs 近 5 日均
  换手 + 当日涨跌」后经 `display_view(turnover_item)` 注入台面；此项为展示
  证据、**不进评分注册表**（不影响下述回归对账）。

### 2. 新增六个经典指标（通达信公开公式自研，进台面 + 进评分注册表）
EXPMA(12,50)、BBI多空指数（(MA3+MA6+MA12+MA24)/4）、DMA平行线差
（MA10−MA50 及其 10 日均线）、TRIX三重平滑（12 三重 EMA + 9 日 TRMA）、
CR能量（26 日，MID=(H+L)/2 口径）、VR量能指标（26 日）。注册表 57 → **63 项**，
家族归属：EXPMA/BBI/DMA/TRIX 入趋势，CR 入动量，VR 入量能。
**未拷入任何 MyTT 代码**（GPL）；MyTT 仅装在仓库外 /tmp venv 当对账尺子。

### 3. 国外小众指标撤下台面（计算与评分不动）
不在保留集的 42 项（Supertrend/Keltner/Donchian/Ichimoku/Aroon/Vortex/
Choppiness/线性回归/8 个洋均线、StochRSI/MFI/TSI/CMO/PPO/AO/UO/KST/
Coppock/Fisher/RVI、NATR/布林带宽/HV/Mass/Ulcer/加速带/Squeeze、CMF/AD/
EFI/KVO/PVT/VWAP、ADX、量能均线）从一切用户可见展示移除：
- 个股/专区/指数/ETF 详情「指标状态」区只渲染台面集（build_site 两处整形、
  build_etf 新增 inds 段、模板 indsHtml 统一渲染 + 人话 + 注脚）；
- 副图选择器去掉 MFI（剩 9 个主流副图：MACD/KDJ/RSI/CCI/BOLL/ATR/OBV/
  威廉/ROC；旧 localStorage 里的 mfi 选择会被自动过滤）；
- 指数诊断卡标签改从台面集挑（index_diag），多空计数仍为全量 63 项口径；
- 本地 web.py UI 同步同口径。
- 展示区注脚（真实计数）：「另有 42 项辅助指标参与综合评分，不单独展示」
  （N = 成功计算数 − 台面注册表项数，逐股实测均为 42 = 63 − 21）。

## 验证证据

- **MyTT 对账**（样本 4 只真实日线：600519/000001/600183/300750）：六个新
  指标共 28 个值逐值比对本站自研实现 vs MyTT 原语（MA/EMA/REF/SUM）独立
  计算——价类型最大差 0.004（BBI 600519：MyTT 1466.9039 vs 本站 1466.90，
  差为本站 value 串 2 位小数取整内）；CR/VR 按本站整数输出口径逐值全等。
  **FAILS: none**。
- **评分回归对账**（基线 worktree @05af798 与改后代码、同一批固定 df CSV
  输入）：4 只样本的老 57 项 dir/text/value/family/name **逐项全等**；新增
  恰为六项；技术分变动 71→69、49→48、70→71、26→26，用「基线目录 + 六新
  项 dir」重算技术分与改后值**逐只全等**——即分数变动 100% 归因于新指标
  加入均值，台面过滤对计算零影响（display_view 不改动 list，已由代码与
  对账双证）。综合分仅经技术分（权重 0.30/0.35）受此影响，其余分量
  （形态/理论/战法）代码未动。
- **子集实测**（真实构建函数）：_process_one 600519/300750 → inds 22 键
  （含 turnover）、inds_hidden=42；_build_index_details 10/10 指数生成、
  inds 21 键、hidden=42；ETF _detail_one 510300 → inds 21 键、hidden=42。
  compute_indicators 单只耗时 0.12s，ETF 全量详情（约 1700 只、12 线程）
  预计新增约 20s，可承受。
- **jsdom 断言 26/26**（四类详情页真实渲染）：台面名单恰为保留集（个股/
  专区 22、指数/ETF 21，顺序一致）；人话说明逐项齐全；注脚 N=42 出现；
  撤下名单 40 词不在指标区、强特征 12 词不在整个详情页；副图恰剩 9 个
  且无 MFI。
- py_compile（6 文件）✓；模板脚本 node --check ✓。
- 未触发 Actions；未动美股仓库；未改评分/共振/决策等计算逻辑。

## 改动文件
app/indicators.py（六新指标 + DISPLAY 规格 + display_view + compute 输出
display/hidden）、tools/build_site.py（个股/指数 inds 整形换 display_view、
换手状态注入、两处「57 项」文案改 63 项）、tools/build_etf.py（详情新增
inds/inds_hidden）、app/index_diag.py（标签只出台面集 + 文案）、
app/web.py（本地 UI 同口径）、tools/site_index_template.html（indsHtml
渲染 desc + 注脚、副图去 MFI、ETF 详情加指标状态区）。

## 遗留说明
- 指数/ETF 详情无「换手率」状态项（无数据口径），已如实缺省不编造；
  ETF 头部有当日换手率数值。
- 全量构建后线上 N 值以逐股实际计算为准（短历史股个别指标算不出时
  hidden 会随之变化，注脚用的是真实计数，不是写死 42）。
