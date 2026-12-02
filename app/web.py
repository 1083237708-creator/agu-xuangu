"""Web 界面：FastAPI + 单页深色 UI（个股分析 / 智能选股）。

运行：uvicorn app.web:app --port 8618
"""
from __future__ import annotations

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse

from .analyze import analyze
from .screen import screen

app = FastAPI(title="多维量化分析（研究版）")

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>多维量化分析 · 道氏/缠论/江恩/波浪</title>
<style>
body{margin:0;background:#0d1117;color:#e6e6e6;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{display:flex;min-height:100vh}
.side{width:180px;background:#11161d;padding:16px 10px;flex:none}
.side h1{font-size:16px;margin:4px 6px 14px;color:#f0b90b}
.nav{display:block;width:100%;text-align:left;background:none;border:0;color:#c9d1d9;padding:10px;border-radius:6px;font-size:14px;cursor:pointer}
.nav.on{background:#1f6feb;color:#fff}
.main{flex:1;padding:18px;overflow:auto}
input,button,select{background:#161b22;color:#e6e6e6;border:1px solid #30363d;border-radius:6px;padding:7px 10px;font-size:14px}
button.go{background:#1f6feb;border-color:#1f6feb;cursor:pointer}
.card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:14px;margin:12px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}
.score{font-size:34px;color:#f0b90b;font-weight:700}
.up{color:#f6465d}.dn{color:#2ebd85}.mid{color:#c9d1d9}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid #30363d;padding:6px 8px;text-align:left;white-space:nowrap}
.tag{display:inline-block;background:#21262d;border:1px solid #30363d;border-radius:10px;padding:1px 8px;margin:2px;font-size:12px}
.tag.b{color:#f6465d;border-color:#f6465d}.tag.s{color:#2ebd85;border-color:#2ebd85}
small{color:#8b949e}
</style></head><body><div class="wrap">
<div class="side"><h1>多维量化分析</h1>
<small>道氏 · 缠论 · 江恩 · 波浪</small>
<button class="nav on" id="navA" onclick="show('a')">个股/指数分析</button>
<button class="nav" id="navS" onclick="show('s')">智能选股</button>
<p><small>研究用途，不构成投资建议。<br>数据：腾讯/新浪/baostock/AKShare（免费无 token）</small></p>
</div>
<div class="main">
<div id="pageA">
  <input id="code" value="sh000001" size="14"> <button class="go" onclick="doAnalyze()">分析</button>
  <span id="aStat"><small>输入代码，如 sh000001 / sz002685 / 600519</small></span>
  <div id="aOut"></div>
</div>
<div id="pageS" style="display:none">
  <button class="go" onclick="doScreen()">刷新选股（全池约需 1-3 分钟）</button>
  <select id="strat"><option value="">全部战法</option><option>趋势突破式</option><option>量价异动式</option><option>超跌反弹式</option><option>趋势确认式</option><option>涨停打板式</option><option>横盘突破式</option><option>空中加油式</option><option>圆弧底式</option><option>缺口战法式</option></select>
  <span id="sStat"></span>
  <div id="sOut"></div>
</div>
</div></div>
<script>
function show(p){document.getElementById('pageA').style.display=p=='a'?'':'none';
document.getElementById('pageS').style.display=p=='s'?'':'none';
document.getElementById('navA').className='nav'+(p=='a'?' on':'');
document.getElementById('navS').className='nav'+(p=='s'?' on':'');}
function dirCls(d){return d>0?'up':(d<0?'dn':'mid')}
function chartSVG(r){
  const ch=r.chart,n=ch.close.length,W=860,H=300,P=30;
  const all=ch.high.concat(ch.low).filter(x=>x>0);
  let mx=Math.max(...all),mn=Math.min(...all);const pad=(mx-mn)*0.05;mx+=pad;mn-=pad;
  const X=i=>P+i*(W-2*P)/(n-1), Y=v=>H-P-(v-mn)/(mx-mn)*(H-2*P);
  let s=`<svg width="100%" viewBox="0 0 ${W} ${H}" style="background:#0d1117">`;
  for(let i=0;i<n;i++){const up=ch.close[i]>=ch.open[i],col=up?'#f6465d':'#2ebd85';
    s+=`<line x1="${X(i)}" y1="${Y(ch.high[i])}" x2="${X(i)}" y2="${Y(ch.low[i])}" stroke="${col}"/>`;
    const y1=Y(Math.max(ch.open[i],ch.close[i])),y2=Y(Math.min(ch.open[i],ch.close[i]));
    s+=`<rect x="${X(i)-1.6}" y="${y1}" width="3.2" height="${Math.max(1,y2-y1)}" fill="${col}"/>`;}
  const line=(arr,col)=>{let d='';for(let i=0;i<n;i++){if(arr[i]>0)d+=(d?'L':'M')+X(i).toFixed(1)+' '+Y(arr[i]).toFixed(1)+' ';}
    return d?`<path d="${d}" fill="none" stroke="${col}" stroke-width="1"/>`:''};
  s+=line(ch.ma5,'#f0b90b')+line(ch.ma20,'#58a6ff')+line(ch.ma60,'#bc8cff');
  const zs=r.theories.chan.zs;
  if(zs){s+=`<rect x="${P}" y="${Y(zs.zg)}" width="${W-2*P}" height="${Math.max(2,Y(zs.zd)-Y(zs.zg))}" fill="#f0b90b" opacity="0.12"/><text x="${P+4}" y="${Y(zs.zg)-3}" fill="#f0b90b" font-size="11">缠论中枢 ${zs.zd}~${zs.zg}</text>`;}
  const lv=r.levels;
  s+=`<line x1="${P}" y1="${Y(lv.support.price)}" x2="${W-P}" y2="${Y(lv.support.price)}" stroke="#2ebd85" stroke-dasharray="4"/><text x="${W-P-150}" y="${Y(lv.support.price)-3}" fill="#2ebd85" font-size="11">支撑 ${lv.support.price}</text>`;
  s+=`<line x1="${P}" y1="${Y(lv.resistance.price)}" x2="${W-P}" y2="${Y(lv.resistance.price)}" stroke="#f6465d" stroke-dasharray="4"/><text x="${W-P-150}" y="${Y(lv.resistance.price)-3}" fill="#f6465d" font-size="11">压力 ${lv.resistance.price}</text>`;
  s+=`<text x="${P}" y="14" fill="#8b949e" font-size="11">${ch.dates[0]} ~ ${ch.dates[n-1]} · 黄MA5 蓝MA20 紫MA60</text></svg>`;
  return s;}
async function doAnalyze(){
  const code=document.getElementById('code').value.trim();
  document.getElementById('aStat').innerHTML='<small>分析中…</small>';
  const r=await (await fetch('/api/analyze?code='+encodeURIComponent(code))).json();
  if(r.error){document.getElementById('aStat').innerHTML='<small>'+r.error+'</small>';return;}
  document.getElementById('aStat').innerHTML='';
  const sc=r.score, th=r.theories;
  const patTags=r.patterns.hits.map(h=>`<span class="tag ${h.dir>0?'b':(h.dir<0?'s':'')}">${h.name}</span>`).join('')||'无';
  const indRows=r.indicators.display.map(i=>`<tr><td>${i.f}</td><td>${i.n}</td><td class="${dirCls(i.d)}">${i.d>0?'多':(i.d<0?'空':'中性')}</td><td>${i.txt}<br><small>${i.desc}</small></td></tr>`).join('');
  const stratRows=r.strategies.details.map(s=>`<tr><td>${s.name}</td><td>${s.hit?'<span class="up">命中</span>':'—'}</td><td><small>${s.desc}</small></td><td><small>${Object.entries(s.values).map(([k,v])=>k+'='+v).join('，')}</small></td></tr>`).join('');
  document.getElementById('aOut').innerHTML=`
  <div class="card"><b style="font-size:18px">${r.name} ${r.code}</b> · ${r.date} 收盘 <b>${r.close}</b>
   <span class="${r.change_pct>=0?'up':'dn'}">${r.change_pct}%</span>
   <div class="score">${sc.composite}</div> 综合评分 · ${sc.lean} · ${sc.action_ref}<br>
   <small>形态分 ${sc.pattern_score} ｜ 技术分 ${sc.tech_score}（指标 ${r.indicators.computed}/${r.indicators.registered} 项成功计算）｜ 理论分 ${sc.theory_score} ｜ 共振 ${r.resonance.text}</small><br>
   <small>关键价位：支撑 ${r.levels.support.price}（${r.levels.support.label||''}）｜ 压力 ${r.levels.resistance.price}（${r.levels.resistance.label||''}）｜ 止损参考 ${r.levels.stop_ref} ｜ 目标参考 ${r.levels.target_ref} ｜ 盈亏比 ${r.levels.risk_reward}</small>
   ${chartSVG(r)}</div>
  <div class="grid">
   <div class="card"><b>四论</b><p>缠论：${th.chan.summary}</p><p>江恩：${th.gann.summary}</p><p>道氏：${th.dow.summary}</p><p>${th.wave.label}（当前段${th.wave.current_leg||''}）</p></div>
   <div class="card"><b>形态命中</b>（蜡烛 ${r.patterns.candle_total} 种库 / 均线 ${r.patterns.ma_total} / 底部 ${r.patterns.bottom_total}）<p>${patTags}</p>
   <b>命中战法</b>（${r.strategies.hit_count}/${r.strategies.total}）：${r.strategies.hits.join('、')||'无'}</div>
  </div>
  <div class="card"><b>战法明细</b><table><tr><th>战法</th><th>命中</th><th>条件</th><th>关键数值</th></tr>${stratRows}</table></div>
  <div class="card"><b>指标体系</b>（多 ${r.indicators.bull} / 空 ${r.indicators.bear} / 中性 ${r.indicators.neutral}）<br><small>另有 ${r.indicators.hidden} 项辅助指标参与综合评分，不单独展示</small><table><tr><th>家族</th><th>指标</th><th>状态</th><th>说明</th></tr>${indRows}</table></div>`;
}
async function doScreen(){
  document.getElementById('sStat').innerHTML='<small>扫描中，请稍候…</small>';
  const st=document.getElementById('strat').value;
  const rows=await (await fetch('/api/screen?n=20'+(st?'&strategy='+encodeURIComponent(st):''))).json();
  document.getElementById('sStat').innerHTML='';
  if(rows.error){document.getElementById('sOut').innerHTML=rows.error;return;}
  const trs=rows.map((x,i)=>`<tr><td>${i+1}</td><td>${x.name}<br><small>${x.code}</small></td><td>${x.close}</td>
   <td class="${x.change_pct>=0?'up':'dn'}">${x.change_pct}%</td><td>${x.pattern_score}</td><td>${x.tech_score}</td>
   <td>${x.resonance}</td><td><b>${x.composite}</b></td><td>${x.lean}</td>
   <td>${x.strategies_hit.join('、')||'—'}</td><td>${x.support.price}</td><td>${x.resistance.price}</td>
   <td>${x.stop_ref}</td><td>${x.target_ref}</td><td>${x.risk_reward??''}</td><td><small>${x.action_ref}</small></td></tr>`).join('');
  document.getElementById('sOut').innerHTML=`<div class="card"><table><tr><th>#</th><th>名称</th><th>现价</th><th>涨幅</th><th>形态分</th><th>技术分</th><th>共振</th><th>综合</th><th>倾向</th><th>命中战法</th><th>支撑</th><th>压力</th><th>止损参考</th><th>目标参考</th><th>盈亏比</th><th>操作建议(研究)</th></tr>${trs}</table></div>`;
}
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTML


@app.get("/api/analyze")
def api_analyze(code: str = Query(...)):
    try:
        return JSONResponse(analyze(code))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"分析失败：{e}"}, status_code=400)


@app.get("/api/screen")
def api_screen(n: int = 20, pool: int = 80, strategy: str | None = None):
    try:
        return JSONResponse(screen(top_n=pool, result_n=n, strategy_filter=strategy))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"选股失败：{e}"}, status_code=400)
