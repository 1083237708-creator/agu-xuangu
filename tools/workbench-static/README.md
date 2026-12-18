# 公开站=血洗工作台 静态化方案（2026-12-18）
结论：能一模一样。公开站现为深色单页模板（site_index_template.html 350KB），工作台为浅色React（App.tsx 10668行+8tab）。改造=工作台client bundle原样发布到agu-xuangu，api.*改读快照JSON，实时价/分时/五日/K线走浏览器直连（market-direct.ts+腾讯qt已现成）。
快照：artifact.invoke_action逐个烘焙read action（A类14无参+B类有限参约12+ETF分页+全量名单），单轮40-60次；盘中30分钟重快照重发布，页眉标快照时间。
降级：AI研判/辩论/一键刷新/现算选股静态版禁用标短徽标，只读存档；任意股分析未预计算标缺失，Top30预快照。
部署：build_site.py index.html改出工作台bundle+assets+snapshot/，数据JSON路径不变（工作台反向同步依赖）。
验证：getDashboard invoke_action实调成功（2026-12-18，tradeDate 2026-12-18）。

## 一期落地（2026-12-18 晚）
- overlay/ = 工作台 client/dist 原样（index.html 仅注入 shim.js）+ snapshot/ 快照 JSON（828 文件，约 12MB）。
- 快照烘焙：read action 全量（A 类 14 无参 + B 类有限参：量化 Top15/30、非主板 4 板、新闻 5 类、复盘日期、条件筛选 13 排序、ETF 3 排序全分页、指数 16×日周月）+ 个股 Top30 全套（详情日周月/分析/计划/辩论/龙虎/分时/五日/盘口）+ 总览/非主板/ETF 信号名单 117 只详情+分析。搜索类（条件筛选/ETF/非主板搜索）由 shim 读 _universe/_etf_universe/_zone_universe 本地算。
- shim.js：拦截 POST ./actions 改读 snapshot/；实时价/分时/五日/K线/五档走 bundle 自带浏览器直连；AI 研判/辩论/现算/刷新只读存档回包；论坛持仓脱敏空档不公开；未预计算个股用同站 data/<code>.json（或 data/x/）映射补齐详情/分析/计划，仍缺失标 found:false。页眉右下短徽标标快照时间。
- 部署：8 个既有部署工作流 upload 前盖 overlay（apply_overlay.py）；新工作流 workbench-static.yml 在 overlay push 时下载最新已发布站点盖 overlay 重部署。数据 JSON 路径不变。
- 重新烘焙：更新 overlay/snapshot 后 push，自动部署。盘中 30 分钟重快照为二期（需定时烘焙通道）。
- 已知缺口：本地烘焙出口拉 K/分时/盘口多失败，详情 bars/分析靠同站 data JSON 补齐；分时/五日/盘口服务端兜底为空（浏览器直连为主通道）；AI 存档为空（aiContent 无存档、辩论无存档）；龙虎个股席位 hasData 全 false。
- 自动同步（2026-12-18补）：此前快照只靠手动烘焙push，周一收盘网址界面会停旧日期。已加3个交易日cron：agu-site-snapshot-intraday-1135午间轻量、agu-site-snapshot-close-1610收盘全量（含bundle字节同步）、agu-site-snapshot-evening-1950晚间龙虎榜/论坛；均含holding脱敏grep=0、海外指数不恢复、部署后curl验tradeDate。工作台本身：1分钟实时/30分钟量化非主板/15:35收盘/18:30论坛；网址数据JSON：GitHub intraday约每分钟、daily-site15:35+19:35备档、lhb18:30、watchdog15分钟stale重触发。盘中网址选股类快照只在11:35更新一次（实时价/分时/K线浏览器直连），非每30分钟全量。
