# 指数筹码峰轮报告（2026-12-10）

补齐同步轮唯一未落地项：A股网站版（agu-xuangu）指数详情加筹码峰。

## 数据核实

- idxdata 的 `k` 由 `tools/build_site.py::_chart_from_df` 生成，含每根
  `o/h/l/c/v`（成交量）与 `fd` 全日期，共 130 根——筹码模型输入齐全，
  无需改构建端数据（仅同步修正了构建端 docstring 与 idxdata note 中
  「筹码不适用」的旧表述）。

## 口径（与侧边栏工作台一致）

- 指数没有换手率 / 流通股本，不能套个股的换手衰减口径。以指数自身
  日线成交量占比（v_i / Σv）代替换手率，喂给与个股**完全同一**的
  `chipsAt` 引擎（逐日衰减 + 当日 [low, high] 三角注入，峰值在
  (开+高+低+收)/4），输出获利比例 / 平均成本 / 90%·70% 区间。
- 页面三处明标「模型估算」：侧栏标题旁标签、侧栏脚注、统计行尾注；
  并写明「非真实筹码」。不冒充 Level-2 / 真实筹码数据。

## 实现（tools/site_index_template.html，纯前端）

- 指数详情 K 线区改与个股同构的 `.krow/.kmain + .kchips` 布局；
  周期栏加「筹码峰 · 开/关」开关（与个股共用 CHIPS_ON）：关则侧栏
  隐藏、K 线全宽。
- 新增 `idxCsrc()`（由 idxdata k 构造合成 csrc，turn = 成交量占比）、
  `renderIdxChipsPanel()`、`updateIdxChipsVisible()`、`updateIdxChips()`，
  复用 `chipsAt` 与 `drawChipsSide`（与主图共用价格轴）。
- 接线与个股一致：setupKline 的 onSel / onView 回调驱动按可见区间 +
  光标实时重算；日/周/月切换（aggSeries 的 map）同样适用。
- 同步修正文案：指数详情「不适用模块」盒、页脚轮次说明中关于指数
  筹码的旧表述（原「仍不适用 / 不硬凑」）。

## 校验

- 模板脚本抽出后 `node --check` 通过；`build_site.py` py_compile 通过。
- 数值测试（node，合成 130 根指数日线走真实 chipsAt + 成交量占比
  turn）：权重和 = 100，均本落在价格区间内，90%/70% 区间有序，
  60 根可见窗口重算结果随窗口变化，<20 根返回 null（页面走缺失文案）。
- 未做页面级点击实测（本机无无头浏览器）；线上生效需等下一次
  daily-site 构建，构建后需线上核对一次。
