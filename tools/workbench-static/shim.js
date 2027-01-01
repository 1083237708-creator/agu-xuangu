/* 公开静态版 shim（2026-12-18 一期）：工作台 client bundle 原样发布，
 * api.* 的 POST ./actions 在浏览器内改读 snapshot/ 快照 JSON。
 * 实时价/分时/五日/K线/五档仍走 bundle 自带浏览器直连（market-direct + 腾讯 qt）。
 * AI 研判/辩论/现算选股/刷新：只读存档回包，不运行。
 * 论坛持仓：脱敏不公开（空档 + 说明）。
 * 未预计算个股：标缺失（found:false），直连 K 线/报价仍可用。 */
(function () {
  var SNAP_AT = "__SNAP_AT__";
  var TRADE_DATE = "__TRADE_DATE__";
  var READONLY = "公开静态版只读：展示 " + SNAP_AT + " 快照存档，AI/现算未运行";
  var origFetch = window.fetch.bind(window);
  var cache = {};

  function stable(o) {
    if (o === null || typeof o !== "object") return JSON.stringify(o);
    if (Array.isArray(o)) return "[" + o.map(stable).join(",") + "]";
    return "{" + Object.keys(o).sort().map(function (k) {
      return JSON.stringify(k) + ":" + stable(o[k]);
    }).join(",") + "}";
  }
  function sha1hex16(s) {
    return crypto.subtle.digest("SHA-1", new TextEncoder().encode(s)).then(function (buf) {
      return Array.from(new Uint8Array(buf)).map(function (b) {
        return b.toString(16).padStart(2, "0");
      }).join("").slice(0, 16);
    });
  }
  function snapUrl(action, args) {
    if (!args || Object.keys(args).length === 0) return Promise.resolve("snapshot/" + action + ".json");
    return sha1hex16(action + "|" + stable(args)).then(function (h) {
      return "snapshot/" + action + "/" + h + ".json";
    });
  }
  function loadJson(url) {
    if (!cache[url]) {
      cache[url] = origFetch(url, { cache: "no-cache" }).then(function (r) {
        if (!r.ok) throw new Error("snapshot miss " + url);
        return r.json();
      });
      cache[url].catch(function () { delete cache[url]; });
    }
    return cache[url];
  }
  function loadSnap(action, args) {
    return snapUrl(action, args).then(loadJson);
  }
  function reply(data) {
    return new Response(JSON.stringify({ data: data }), {
      status: 200, headers: { "content-type": "application/json" },
    });
  }

  var emptyDetail = function (period) {
    return { found: false, period: period || "day", barsSource: "site", barsPending: false,
      noAnalysis: true, perf: { egressUsed: 0, egressLimit: 0, elapsedMs: 0, winner: null },
      quote: null, bars: [], indicators: null, chips: null, tradeDate: TRADE_DATE };
  };

  function fallback(action, args) {
    var code = (args && args.code) || "";
    switch (action) {
      case "getStockDetail": return emptyDetail(args && args.period);
      case "getStockAnalysis":
        return { found: false, quote: null, analysis: null, aiContent: "", aiDate: null,
          barLastDate: null, tradeDate: TRADE_DATE, degraded: true };
      case "getMinuteChart":
        return { found: false, date: null, prevClose: null, source: null, elapsedMs: null, points: [] };
      case "getFiveDayChart":
        return { found: false, date: null, prevClose: null, points: [] };
      case "getBookPanel":
        return { found: false, symbol: null, missing: "公开静态版：五档走浏览器直连，分笔聚合未预计算",
          book: null, bookMissing: "静态版未预计算", deals: null, dealsMissing: "静态版未预计算" };
      case "getDebate":
        return { doc: null, tradeDate: null, createdAt: null };
      case "getLhbStock":
        return { code: code, hasData: false, verifiedEmpty: false,
          checkedAt: new Date().toISOString(), source: "公开静态版未预计算",
          backupChecked: false, recordsShown: 0,
          latestPower: null, listCount: 0, lastDate: null,
          totalNetYi: 0, records: [], seatsTop: [], seatsBottom: [],
          note: "公开静态版未预计算该股席位累计（未核实，不能据此判断未上榜；工作台内双源核查）",
          fetchedAt: new Date().toISOString(), stale: true };
      case "getStockFundamentals":
        return { code: code, hasData: false, isFund: false, valuation: null,
          finance: null, holders: null, north: null, concepts: [],
          missing: ["估值", "财报杜邦", "股东户数", "概念板块"], partial: true,
          note: "公开静态版未预计算基本面（工作台内东财真数据）",
          fetchedAt: new Date().toISOString(), stale: true };
      case "getLiveQuotes":
        return { asOf: new Date().toISOString(), quoteStamp: null, quotes: [], indices: [] };
      case "getStockPlan": return null; // handled by caller (shape from baked template)
      default: return undefined;
    }
  }

  function screenerSearch(args) {
    return loadJson("snapshot/_universe.json").then(function (u) {
      var q = String(args.query || "").trim();
      var rows = u.rows.filter(function (r) { return r.code.indexOf(q) >= 0 || r.name.indexOf(q) >= 0; });
      var total = rows.length;
      var sort = args.sort || "amount";
      var key = { changeDesc: "changePercent", changeAsc: "changePercent", amount: "amount",
        volume: "volume", turnoverRatio: "turnoverRatio", amplitude: "amplitude",
        mktcap: "mktcap", nmc: "nmc", price: "price", per: "per", pb: "pb" }[sort];
      rows.sort(function (a, b) {
        if (sort === "score") return (b.score == null ? -1e9 : b.score) - (a.score == null ? -1e9 : a.score);
        if (sort === "volRatio") return (b.volRatio == null ? -1e9 : b.volRatio) - (a.volRatio == null ? -1e9 : a.volRatio);
        var av = a[key], bv = b[key];
        if (av == null && bv == null) return 0;
        if (av == null) return 1;
        if (bv == null) return -1;
        return (sort === "changeAsc" || sort === "per" || sort === "pb") ? av - bv : bv - av;
      });
      return { tradeDate: u.tradeDate, scoreDate: u.scoreDate || null, scoredCount: u.scoredCount || 0, total: total, rows: rows.slice(0, args.limit || 60) };
    });
  }

  function etfSearch(args) {
    return loadJson("snapshot/_etf_universe.json").then(function (u) {
      var q = String(args.query || "").trim();
      var rows = u.rows.filter(function (r) { return !q || r.code.indexOf(q) >= 0 || r.name.indexOf(q) >= 0; });
      var total = rows.length;
      rows.sort(function (a, b) {
        if (args.sort === "changeDesc") return b.changePercent - a.changePercent;
        if (args.sort === "changeAsc") return a.changePercent - b.changePercent;
        return b.amount - a.amount;
      });
      var offset = args.offset || 0, limit = args.limit || 30;
      return { tradeDate: u.tradeDate, snapshotTradeDate: u.snapshotTradeDate, lagging: u.lagging,
        total: total, sourceNote: u.sourceNote, categories: u.categories,
        rows: rows.slice(offset, offset + limit) };
    });
  }

  function zoneSearch(args) {
    return loadJson("snapshot/_zone_universe.json").then(function (u) {
      var q = String(args.query || "").trim().replace(/\s+/g, "").toUpperCase();
      var rank = function (r) {
        return r.code === q ? 0 : r.code.indexOf(q) === 0 ? 1
          : r.name.toUpperCase().indexOf(q) === 0 ? 2 : 3;
      };
      var hits = u.rows.filter(function (r) {
        return r.code.indexOf(q) >= 0 || r.name.toUpperCase().indexOf(q) >= 0;
      }).sort(function (a, b) { return rank(a) - rank(b) || b.amount - a.amount; });
      return { rows: hits.slice(0, 30).map(function (r) {
          return { code: r.code, name: r.name, board: r.board, price: r.price, changePercent: r.changePercent };
        }), total: hits.length, scopeTotal: u.rows.length, tradeDate: u.tradeDate };
    });
  }

  function allSearch(args) {
    return Promise.all([
      loadJson("snapshot/_universe.json"),
      loadJson("snapshot/_zone_universe.json"),
      loadJson("snapshot/_etf_universe.json"),
    ]).then(function (us) {
      var q = String(args.query || "").trim().replace(/\s+/g, "").toUpperCase();
      var rows = [];
      us[0].rows.forEach(function (r) {
        rows.push({ code: r.code, name: r.name, board: "主板", price: r.price,
          changePercent: r.changePercent, amount: r.amount || 0, hot: false });
      });
      us[1].rows.forEach(function (r) {
        rows.push({ code: r.code, name: r.name,
          board: { cyb: "创业板", kcb: "科创板", st: "ST" }[r.board] || r.board,
          price: r.price, changePercent: r.changePercent,
          amount: r.amount || 0, hot: false });
      });
      us[2].rows.forEach(function (r) {
        rows.push({ code: r.code, name: r.name, board: "ETF", price: r.price,
          changePercent: r.changePercent, amount: r.amount || 0, hot: false });
      });
      var rank = function (r) {
        return r.code === q ? 0 : r.code.indexOf(q) === 0 ? 1
          : r.name.toUpperCase().indexOf(q) === 0 ? 2 : 3;
      };
      var hits = !q ? [] : rows.filter(function (r) {
        return r.code.indexOf(q) >= 0 || r.name.toUpperCase().indexOf(q) >= 0;
      }).sort(function (a, b) { return rank(a) - rank(b) || b.amount - a.amount; });
      return { rows: hits.slice(0, 30), total: hits.length, hotChips: [],
        tradeDate: us[0].tradeDate };
    });
  }

  function mutation(action, args) {
    switch (action) {
      case "refreshSnapshot":
        return Promise.resolve({ ok: false, error: READONLY, tradeDate: TRADE_DATE, stockCount: 0 });
      case "refreshData":
        return Promise.resolve({ ok: false, error: READONLY, tradeDate: TRADE_DATE, stockCount: 0, newsCount: 0,
          zoneCount: 0, zoneTradeDate: TRADE_DATE, zoneError: null, quantCount: 0,
          quantTradeDate: TRADE_DATE, quantError: null, zoneScoreCount: 0,
          zoneScoreTradeDate: TRADE_DATE, zoneScoreError: null, moodTradeDate: null,
          moodError: null, nationalTradeDate: null, nationalError: null });
      case "runQuantScreen":
        return Promise.resolve({ ok: false, error: READONLY, tradeDate: TRADE_DATE, count: 0, degraded: true,
          skipped: 0, note: READONLY + "；现算选股已禁用" });
      case "refreshZoneScreen":
        return Promise.resolve({ ok: false, error: READONLY, tradeDate: TRADE_DATE, count: 0, note: READONLY });
      case "refreshForumAll":
        return Promise.resolve({ holdings: { ok: false, error: "公开版脱敏不公开" },
          lhb: { ok: false, error: READONLY }, board: { ok: false, error: READONLY },
          seats: { ok: false, error: READONLY }, jiuyan: { ok: false, error: READONLY } });
      case "refreshForumLhb": case "refreshForumHoldings":
        return Promise.resolve({ ok: false, error: READONLY });
      case "aiAnalyzeStock":
        return Promise.resolve({ ok: false, error: READONLY, content: READONLY + "（AI 研判未运行，只读存档）" });
      case "generateAiReview":
        return Promise.resolve({ ok: false, error: READONLY, tradeDate: TRADE_DATE, content: READONLY + "（AI 复盘未运行，只读存档）" });
      case "runDebate":
        return loadSnap("getDebate", { code: args.code }).catch(function () { return { doc: null }; })
          .then(function (d) {
            if (d && d.doc) return { ok: true, doc: d.doc, tradeDate: d.tradeDate || TRADE_DATE };
            var seat = function (s) { return { seat: s, stance: "证据不足", evidence: [], risk: READONLY }; };
            return { ok: false, error: READONLY, tradeDate: TRADE_DATE, doc: {
              seats: [seat("技术席"), seat("量价席"), seat("消息席"), seat("风控席")],
              disagreements: [], verify: [], summary: READONLY + "（多席研判只读存档，该股无存档）" } };
          });
      case "runAcceptanceCheck":
        // 只读存档不是刚跑的验收：带 ok:false 标清，不冒充本次通过。
        return loadSnap("getAcceptance", {}).then(function (d) {
          return Object.assign({}, d, { ok: false, error: READONLY });
        });
      case "bootstrapSeed":
        return Promise.resolve({ ok: false, error: READONLY });
      default:
        return null;
    }
  }

  /* 同站数据补齐：snapshot 未预计算/烘焙时 K 线源失败的个股，
   * 用同站 data/<code>.json（主板）或 data/x/<code>.json（非主板，
   * 每日构建的真实深算结果）映射成 action 形状。 */
  function siteStock(code) {
    return loadJson("data/" + code + ".json").catch(function () {
      return loadJson("data/x/" + code + ".json");
    });
  }
  function siteBars(s, period) {
    var k = s.k, bars = [];
    for (var i = 0; i < k.c.length; i++) {
      bars.push({ date: k.fd[i], open: k.o[i], close: k.c[i], high: k.h[i], low: k.l[i],
        volume: k.v[i], amount: 0, turnover: 0,
        changePercent: i > 0 && k.c[i - 1] ? (k.c[i] / k.c[i - 1] - 1) * 100 : 0 });
    }
    if (period === "day") return bars;
    var out = [], cur = null, keyOf = function (d) {
      if (period === "month") return d.slice(0, 7);
      var dt = new Date(d + "T00:00:00Z");
      var day = (dt.getUTCDay() + 6) % 7;
      dt.setUTCDate(dt.getUTCDate() - day);
      return dt.toISOString().slice(0, 10);
    };
    bars.forEach(function (b) {
      var key = keyOf(b.date);
      if (!cur || cur._k !== key) {
        cur = { _k: key, date: b.date, open: b.open, close: b.close, high: b.high,
          low: b.low, volume: b.volume, amount: 0, turnover: 0, changePercent: 0 };
        out.push(cur);
      } else {
        cur.date = b.date; cur.close = b.close;
        cur.high = Math.max(cur.high, b.high); cur.low = Math.min(cur.low, b.low);
        cur.volume += b.volume;
      }
    });
    out.forEach(function (b, i) {
      b.changePercent = i > 0 && out[i - 1].close ? (b.close / out[i - 1].close - 1) * 100 : 0;
      delete b._k;
    });
    return out;
  }
  function siteQuote(s) {
    var prev = s.chg != null && s.close ? s.close / (1 + s.chg / 100) : s.close;
    return { code: s.plain, symbol: s.code, name: s.name,
      market: s.code.indexOf("sh") === 0 ? "SH" : "SZ", price: s.close,
      change: s.close - prev, changePercent: s.chg, open: s.open, high: s.high,
      low: s.low, prevClose: prev, volume: s.vol, amount: 0,
      turnoverRatio: s.turn || 0, amplitude: prev ? (s.high - s.low) / prev * 100 : 0,
      per: (s.fund && s.fund.pe) || null, pb: (s.fund && s.fund.pb) || null,
      mktcap: (s.fund && s.fund.mktcap) || null, nmc: (s.fund && s.fund.nmc) || null };
  }
  function siteDetail(code, period, baked) {
    return siteStock(code).then(function (s) {
      var bars = siteBars(s, period || "day");
      var k = s.k, last = function (a) { return a && a.length ? a[a.length - 1] : null; };
      var chips = null;
      if (s.chips && s.chips.available && s.chips.bins) {
        chips = { buckets: s.chips.bins.map(function (p, i) {
            return { price: p, pct: (s.chips.weights[i] || 0) * 100 }; }),
          profitPct: s.chips.profit_pct, avgCost: s.chips.avg_cost, price: s.chips.current };
      }
      return { found: true, period: period || "day", barsSource: "site", barsPending: false,
        noAnalysis: false,
        perf: { egressUsed: 0, egressLimit: 0, elapsedMs: 0, winner: "site" },
        quote: (baked && baked.quote) || siteQuote(s), bars: bars,
        indicators: { ma1: s.close, ma5: last(k.ma5), ma10: last(k.ma10), ma20: last(k.ma20),
          ma30: null, ma60: last(k.ma60), volRatio: null, macdDif: null, macdDea: null,
          macdHist: null, streak: 0, tags: [] },
        chips: chips, tradeDate: TRADE_DATE };
    });
  }
  function siteAnalysis(code, baked) {
    return siteStock(code).then(function (s) {
      var k = s.k, hi = function (a, n) { return Math.max.apply(null, a.slice(-n)); };
      var lo = function (a, n) { return Math.min.apply(null, a.slice(-n)); };
      var groups = {};
      (s.pats || []).forEach(function (p) {
        if (p.g) { (groups[p.g] = groups[p.g] || []).push(p.n); }
      });
      var a = {
        patterns: (s.pats || []).map(function (p) {
          return { name: p.n, dir: p.d, note: (p.k || "") + (p.ago ? " · " + p.ago + "日前" : "") }; }),
        maPatterns: [], bottomPatterns: [],
        indicators: (s.inds || []).concat(s.inds_hidden || []).map(function (i) {
          return { name: i.n, dir: i.d, note: i.txt, family: i.f || "" }; }),
        theories: (s.th || []).map(function (t) {
          return { name: t.k, dir: t.d, note: t.txt + (t.x ? "（" + t.x + "）" : ""),
            key: { "缠论": "chan", "江恩": "gann", "道氏": "dow", "波浪": "wave" }[t.k] || t.k }; }),
        strategies: (s.strats || []).map(function (n) {
          return { name: n, hit: true, strength: 0, note: "站点深算命中" }; }),
        patternScore: s.score.p, techScore: s.score.t, theoryScore: s.score.th,
        composite: s.score.c, resonanceBull: s.res.bull, resonanceBear: s.res.bear,
        bias: s.score.lean, riskNote: s.score.risk || "",
        support: s.lvl.sup.price, resistance: s.lvl.res.price,
        stopRef: s.lvl.stop, targetRef: s.lvl.target, rr: s.lvl.rr,
        chg5: s.chg5 || 0, chg20: s.chg20 || 0,
        structure: { zhongshu: null,
          chan: { fractals: [], bis: [], segments: [], zhongshus: [], signals: [],
            state: "", note: "公开静态版：缠论精算见站点数据口径，此处未映射" },
          gannLevels: ((s.struct && s.struct.ladder) || []).map(function (x) { return x.v; }),
          gannPos: 0.5, hi60: hi(k.h, 60), lo60: lo(k.l, 60), hi20: hi(k.h, 20), lo20: lo(k.l, 20),
          pivots: ((s.struct && s.struct.swings) || []).map(function (w) {
            return { date: w.d, price: w.p, kind: w.t }; }),
          pos250: (s.stg && s.stg.f && s.stg.f.pos250) || 0 },
        stage: (s.stg && s.stg.stage) || "结构不明",
        stageBasis: (s.stg && s.stg.basis) || "", stageNote: "",
        tactics: (s.tc || []).map(function (n) { return { name: n, dir: 0, note: "" }; }),
        patternGroups: groups,
        gann: { available: !!(s.ge && s.ge.ok), note: (s.ge && s.ge.note) || "",
          dims: s.ge && s.ge.dims, counts: s.ge && s.ge.counts,
          signals: (s.ge && s.ge.sig) || [],
          ruleStats: ((s.ge && s.ge.stats) || []).map(function (r) {
            return { rule: r.rule || "", name: r.name || "", note: r.note || "",
              triggers: r.triggers || 0, win5: r.win5, avg5: r.avg5,
              win20: r.win20, avg20: r.avg20, sampleNote: r.sample_note || r.sampleNote || "" }; }),
          confluence: ((s.ge && s.ge.conf) || []).map(function (c) {
            return { price: c.price, side: c.label, families: [], sources: c.sources || [],
              strong: false }; }),
          angles: null },
        strategyBacktest: { available: !!(s.ss && s.ss.length),
          exitRule: s.ss_note || "", statsNote: "本标的历史样本，不代表未来",
          strategies: (s.ss || []).map(function (r) {
            return { name: r.name,
              lastSignal: r.last_signal ? { date: r.last_signal.date,
                dir: r.last_signal.dir === "多" ? 1 : -1, price: r.last_signal.price } : null,
              state: r.state, stateSince: r.state_since, triggers: r.triggers,
              win5: r.win5, avg5: r.avg5, win20: r.win20, avg20: r.avg20,
              sampleNote: r.sample_note || "" }; }) },
        tradePlan: { direction: (s.dec && s.dec.plan && s.dec.plan.dir) || s.score.lean,
          entry: (s.dec && s.dec.plan && s.dec.plan.entry) || s.close,
          stop: (s.dec && s.dec.plan && s.dec.plan.stop) || s.lvl.stop,
          target1: (s.dec && s.dec.plan && s.dec.plan.t1) || s.lvl.target,
          target2: (s.dec && s.dec.plan && s.dec.plan.t2) || s.lvl.target,
          positionNote: (s.dec && s.dec.trg) || "" },
      };
      var barLast = k.fd && k.fd.length ? k.fd[k.fd.length - 1] : null;
      return { found: true, quote: (baked && baked.quote) || siteQuote(s), analysis: a,
        aiContent: (baked && baked.aiContent) || "", aiDate: (baked && baked.aiDate) || null,
        barLastDate: barLast, tradeDate: TRADE_DATE,
        degraded: !barLast || barLast < TRADE_DATE };
    });
  }
  function sitePlan(code, baked) {
    return Promise.all([siteStock(code), loadJson("snapshot/_plan_template.json")])
      .then(function (r) {
        var s = r[0], t = JSON.parse(JSON.stringify(r[1])), tp = s.tplan;
        if (!tp || !tp.available) return baked || t;
        t.found = true;
        t.tradeDate = TRADE_DATE;
        t.barLastDate = t.barLastDate || null;
        t.degraded = !!t.degraded;
        t.tradePlan = Object.assign({}, t.tradePlan, { available: true,
          anchorType: tp.anchor ? "big-yang" : "none", fallbackLabel: null,
          rule: tp.rule || "", note: tp.note || "", missing: null, price: tp.price,
          anchor: tp.anchor ? { date: tp.anchor.date, daysAgo: tp.anchor.days_ago,
            chg: tp.anchor.chg, volRatio: tp.anchor.vol_ratio, open: tp.anchor.open,
            close: tp.anchor.close, high: tp.anchor.high, low: tp.anchor.low } : null,
          levels: tp.levels || [], stop: tp.stop || null, target: tp.target || null,
          rr: tp.rr != null ? tp.rr : null, rrNote: tp.rr_note || null });
        return t;
      });
  }

  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : (input && input.url) || "";
    var method = (init && init.method) || (input && input.method) || "GET";
    if (method.toUpperCase() !== "POST" || !/\/actions(\?|$)/.test(url)) {
      return origFetch(input, init);
    }
    var body;
    try { body = JSON.parse(init.body); } catch (e) { return origFetch(input, init); }
    var action = body.action, args = body.args || {};
    var mut = mutation(action, args);
    if (mut) return mut.then(reply);
    if (action === "getForumHoldings") {
      return Promise.resolve(reply({ fetchedAt: null,
        lastError: "公开版已脱敏：论坛持仓不公开",
        wanzhu: null, tgb: null, jisilu: null,
        errors: { wanzhu: "公开版脱敏不公开", tgb: "公开版脱敏不公开", jisilu: "公开版脱敏不公开" } }));
    }
    if (action === "getScreener" && args.query) return screenerSearch(args).then(reply);
    if (action === "getEtfs") return etfSearch(args).then(reply);
    if (action === "searchZoneStocks") return zoneSearch(args).then(reply);
    if (action === "searchAllStocks") return allSearch(args).then(reply);
    if (action === "getQuantScreen" && args.strategy) {
      return loadSnap("getQuantScreen", { strategy: "", limit: 30 }).then(function (d) {
        var rows = (d.rows || []).filter(function (r) {
          return (r.strategies || []).indexOf(args.strategy) >= 0;
        }).slice(0, args.limit || 30);
        return reply(Object.assign({}, d, { rows: rows }));
      });
    }
    return loadSnap(action, args).then(function (d) {
      if (action === "getStockDetail" && (!d.bars || d.bars.length === 0)) {
        return siteDetail(args.code, args.period, d).then(reply).catch(function () { return reply(d); });
      }
      if (action === "getStockAnalysis" && !d.analysis) {
        return siteAnalysis(args.code, d).then(reply).catch(function () { return reply(d); });
      }
      if (action === "getStockPlan" && (!d.found || !d.tradePlan.available)) {
        return sitePlan(args.code, d).then(reply).catch(function () { return reply(d); });
      }
      return reply(d);
    }).catch(function () {
      if (action === "getStockDetail") {
        return siteDetail(args.code, args.period, null).then(reply)
          .catch(function () { return reply(emptyDetail(args.period)); });
      }
      if (action === "getStockAnalysis") {
        return siteAnalysis(args.code, null).then(reply)
          .catch(function () { return reply(fallback(action, args)); });
      }
      if (action === "getStockPlan") {
        return sitePlan(args.code, null).then(reply)
          .catch(function () { return loadJson("snapshot/_plan_template.json").then(reply); });
      }
      if (action === "getReview" && args.date) {
        return loadSnap("getReview", { date: "" }).then(reply);
      }
      var fb = fallback(action, args);
      if (fb !== undefined && fb !== null) return reply(fb);
      return new Response(JSON.stringify({ error: "公开静态版未预计算：" + action }),
        { status: 404, headers: { "content-type": "application/json" } });
    });
  };

  /* 页眉快照徽标：短徽标，不占版面 */
  function badge() {
    if (document.getElementById("wb-static-badge")) return;
    var el = document.createElement("div");
    el.id = "wb-static-badge";
    el.textContent = "公开静态版 · 快照 " + SNAP_AT + " · AI只读存档 · 论坛持仓已脱敏";
    el.style.cssText = "position:fixed;right:8px;bottom:calc(env(safe-area-inset-bottom, 0px) + 96px);z-index:99999;" +
      "background:rgba(20,24,28,.82);color:#e8edf0;font-size:11px;line-height:1;" +
      "padding:5px 8px;border-radius:999px;pointer-events:none;" +
      "font-family:system-ui,-apple-system,'PingFang SC','Microsoft YaHei',sans-serif";
    document.body.appendChild(el);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", badge);
  else badge();
})();
