/* 我的思考图：在 Obsidian 里画和审批台「我的思考」一模一样的关系图和话题树。
   - 打开 `我的思考/我的思考 关系图.thinkmap` 就是这张图；这个文件只是入口，内容不用管。
   - 画图代码照搬审批台（_系统/审批台/index.html）里的 graphMap / buildGraph / treeCanvas /
     relPanel / panel，只去掉了要连审批台数据的「有补充或不同看法」输入框，问题面板里多一个「在 Obsidian 里打开这一页」。
     审批台的画法改了，这里要一起改。
   - 数据读 `_系统/数据/thinking/`（_系统/工具/思考导出.py 生成，和审批台读的是同一份），文件一变自动重画。
   - d3 是 npm 上的 d3 7.8.5（d3.min.js），放在本文件夹；本地审批台也用这一份。 */
const obsidian = require("obsidian");
const DIR = "_系统/数据/thinking";
const VIEW = "thinking-map";
const GCOL = ["#5B82C5","#3E9C76","#C2913A","#9065C4","#C96A55","#4A93A3"];

function createMap(plugin, host){
  const d3 = plugin.d3, app = plugin.app;
  const S = {thinking:{}, topic:null, inTree:false, openQ:null, openRel:null, more:new Set(), scroll:{}, gpos:null, gzoom:null, gfocus:null, gv:null, overlay:null};

  // 按钮用 div 做：Obsidian 自己给 <button> 加了底色、阴影、固定高度，会把样子改掉
  function el(tag, attrs, ...kids){
    const isBtn = tag === "button";
    const n = document.createElement(isBtn ? "div" : tag);
    if(isBtn){ n.setAttribute("role", "button"); n.setAttribute("tabindex", "0");
      n.addEventListener("keydown", e => { if(e.key === "Enter" || e.key === " "){ e.preventDefault(); n.click(); } }); }
    if(attrs) for(const k in attrs){ const v = attrs[k]; if(v == null || v === false) continue;
      if(k === "class") n.className = v; else if(k.startsWith("on")) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v === true ? "" : v); }
    for(const k of kids.flat()){ if(k == null || k === false) continue; n.append(k instanceof Node ? k : document.createTextNode(String(k))); }
    return n;
  }
  const scroller = () => host.closest(".view-content");
  const toTop = () => { const sc = scroller(); if(sc) sc.scrollTop = 0; };

  // ---------- 数据 ----------
  const G = () => S.thinking.graph || null;
  const node = id => { const g = G(); return g && g.nodes ? g.nodes[id] : null; };
  const page = id => S.thinking[id] || null;
  function children(id){ const g = G(); if(!g) return []; return Object.keys(g.nodes).filter(x => g.nodes[x].parent === id).sort((a, b) => ((g.nodes[a].order || 0) - (g.nodes[b].order || 0)) || a.localeCompare(b)); }
  function ancestors(id){ const out = []; let n = node(id), k = 0; while(n && n.parent && k++ < 20){ out.unshift(n.parent); n = node(n.parent); } return out; }
  function relatedOf(id){ const g = G(); if(!g) return []; return (g.related||[]).filter(r => r.a === id || r.b === id).map(r => ({id: r.a === id ? r.b : r.a, why:r.why, type:r.type || ""})); }
  function topicLinks(g){
    const w = {}, why = {};
    (g.related||[]).forEach(r => { const a = node(r.a), b = node(r.b); if(a && b && a.topic !== b.topic){ const k = [a.topic, b.topic].sort().join("|"); w[k] = (w[k] || 0) + 1; (why[k] = why[k] || []).push(r.why || ""); } });
    return Object.keys(w).map(k => { const [a, b] = k.split("|"); return {a, b, w:w[k], why:why[k]}; });
  }
  const viewLine = id => { const p = page(id), n = node(id); return ((p && (p.now||[])[0]) || (n && n.view) || ""); };

  // ---------- 我的思考 ----------
  function pageThink(main){
    const g = G();
    if(!g || !(g.topics||[]).length){ main.append(el("div",{class:"empty"}, "还没有内容。")); return; }
    if(!S.inTree || !g.topics.some(t => t.id === S.topic)){
      S.inTree = false;
      main.append(el("div",{class:"thinkhead"}, el("h2",null,"我的思考")));
      main.append(graphMap(g));
    } else {
      const t = g.topics.find(x => x.id === S.topic);
      const conn = topicLinks(g).filter(l => l.a === t.id || l.b === t.id).map(l => ({o:g.topics.find(x => x.id === (l.a === t.id ? l.b : l.a)), w:l.w, key:[l.a, l.b].sort().join("|")})).filter(c => c.o);
      main.append(el("div",{class:"treehead"},
        el("button",{class:"linkbtn", onclick:() => { S.inTree = false; S.openQ = null; render(); }}, "← 回到全部话题"),
        el("h2",null, (t.short || t.name) + " · 思维导图"),
        conn.length ? el("div",{class:"conn"}, conn.map(c => el("button",{class:"chip mini", onclick:() => { S.openRel = c.key; render(); }}, "和「" + c.o.name + "」有 " + c.w + " 处相关"))) : null));
      main.append(treeCanvas(t));
    }
  }

  // 两个话题之间相关的是哪几对问题
  function relPanel(g, key){
    const [a, b] = key.split("|"), ta = g.topics.find(t => t.id === a), tb = g.topics.find(t => t.id === b);
    const pairs = (g.related||[]).filter(r => node(r.a) && node(r.b) && [node(r.a).topic, node(r.b).topic].sort().join("|") === key)
      .map(r => node(r.a).topic === a ? r : {a:r.b, b:r.a, why:r.why});
    const close = () => { S.openRel = null; render(); };
    const go = id => { S.openRel = null; S.inTree = true; S.topic = node(id).topic; S.openQ = id; render(); };
    const box = el("aside",{class:"panel", role:"dialog", "aria-label":"相关的问题"},
      el("div",{class:"pnav"}, el("button",{class:"linkbtn", onclick:close}, "× 关闭")),
      el("h2",{class:"qtitle"}, "「" + (ta ? ta.name : a) + "」和「" + (tb ? tb.name : b) + "」相关的 " + pairs.length + " 处"),
      pairs.map(r => el("div",{class:"relpair"},
        el("div",{class:"relq"}, el("button",{class:"chip", onclick:() => go(r.a)}, node(r.a).title), el("span",{class:"relx"}, "↔"), el("button",{class:"chip", onclick:() => go(r.b)}, node(r.b).title)),
        r.why ? el("p",{class:"relwhy"}, r.why) : null)));
    return el("div",{class:"scrim", onclick:e => { if(e.target === e.currentTarget) close(); }}, box);
  }

  // 关系图（照 Obsidian 关系图谱做，用 canvas 画）
  function graphMap(g){
    if(!d3){ return el("p",{class:"empty"}, "画图用的库没加载出来。"); }
    const ids = Object.keys(g.nodes);
    const links = ids.filter(id => g.nodes[id].parent && g.nodes[g.nodes[id].parent]).map(id => ({source:g.nodes[id].parent, target:id, kind:"tree"}))
      .concat((g.related||[]).filter(r => g.nodes[r.a] && g.nodes[r.b]).map(r => ({source:r.a, target:r.b, kind:"rel", why:r.why, type:r.type || ""})));
    const sig = ids.join(",") + "|" + links.map(l => l.source + ">" + l.target + l.type).join(",") + "|" + ids.map(id => g.nodes[id].title).join("");
    if(!S.gv || S.gv.sig !== sig){ if(S.gv) S.gv.destroy(); S.gv = buildGraph(g, ids, links, sig); }
    S.gv.update();
    return S.gv.root;
  }
  function buildGraph(g, ids, links, sig){
    const tix = Object.fromEntries(g.topics.map((t, i) => [t.id, i]));
    const roots = new Set(g.topics.map(t => t.root));
    const deg = {}; links.forEach(l => { deg[l.source] = (deg[l.source]||0) + 1; deg[l.target] = (deg[l.target]||0) + 1; });
    const rootLabel = id => { const tp = g.topics.find(t => t.root === id); return tp ? (tp.short || tp.name) : g.nodes[id].title; };
    const mctx = document.createElement("canvas").getContext("2d"); mctx.font = "700 14px 'Noto Sans SC','PingFang SC',sans-serif";
    const pill = {}; roots.forEach(id => { const w = mctx.measureText(rootLabel(id)).width + 28; pill[id] = {w, h:30}; });
    const rad = id => roots.has(id) ? pill[id].w / 2 : 2.4 + Math.sqrt(deg[id]||0);
    const col = id => GCOL[tix[g.nodes[id].topic] % 6];
    const wrap = el("div",{class:"gwrap"}), cv = el("canvas",{class:"gcanvas", role:"img", "aria-label":"我的思考：问题之间的关系图"});
    wrap.append(cv);
    const ctx = cv.getContext("2d");
    let W = 0, H = 0, dpr = 1;
    const size = () => { const narrow = window.innerWidth < 640; W = Math.max(300, wrap.clientWidth || (host.clientWidth - 32) || 900); H = narrow ? 560 : Math.round(Math.min(820, Math.max(560, window.innerHeight * 0.76)));
      dpr = window.devicePixelRatio || 1; cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + "px"; cv.style.height = H + "px"; };
    size();
    const nodes = ids.map(id => { const p = S.gpos && S.gpos[id]; return {id, x: p ? p.x : (Math.random() - .5) * 300, y: p ? p.y : (Math.random() - .5) * 300, hl:0, dim:0}; });
    const byId = Object.fromEntries(nodes.map(n => [n.id, n]));
    const L = links.map(l => Object.assign({}, l, {s:byId[l.source], t:byId[l.target], hl:0}));
    const nb = {}; L.forEach(l => { (nb[l.source] = nb[l.source] || new Set()).add(l.target); (nb[l.target] = nb[l.target] || new Set()).add(l.source); });
    const n0 = g.topics.length;
    const centers = Object.fromEntries(g.topics.map((t, i) => { const a = -Math.PI / 2 + i / n0 * 2 * Math.PI; return [t.id, {x: Math.cos(a) * 120, y: Math.sin(a) * 120}]; }));
    const sim = d3.forceSimulation(nodes)
      .force("link", d3.forceLink(L.map(l => ({source:l.s, target:l.t, kind:l.kind}))).distance(l => l.kind === "rel" ? 90 : 34).strength(l => l.kind === "rel" ? 0.1 : 0.9))
      .force("charge", d3.forceManyBody().strength(-80).distanceMax(320))
      .force("collide", d3.forceCollide(d => roots.has(d.id) ? pill[d.id].w / 2 + 4 : rad(d.id) + 5).iterations(3))
      .force("x", d3.forceX(d => centers[g.nodes[d.id].topic].x).strength(0.04))
      .force("y", d3.forceY(d => centers[g.nodes[d.id].topic].y).strength(0.04))
      .alphaDecay(0.025).velocityDecay(0.35);
    const fresh = !S.gpos;
    if(fresh){ sim.stop(); for(let i = 0; i < 320; i++) sim.tick(); sim.alpha(0.04).restart(); } else sim.alpha(0.08);
    sim.on("tick", () => { S.gpos = S.gpos || {}; nodes.forEach(n => { S.gpos[n.id] = {x:n.x, y:n.y}; }); });
    let tr = S.gzoom || d3.zoomIdentity;
    const zoom = d3.zoom().scaleExtent([0.25, 6]).on("zoom", ev => { tr = ev.transform; S.gzoom = tr; });
    const sel = d3.select(cv);
    const fitT = () => { let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9; nodes.forEach(n => { x0 = Math.min(x0, n.x); x1 = Math.max(x1, n.x); y0 = Math.min(y0, n.y); y1 = Math.max(y1, n.y); });
      const k = Math.min(2.6, (W - 120) / Math.max(1, x1 - x0), (H - 100) / Math.max(1, y1 - y0)); return d3.zoomIdentity.translate(W / 2 - k * (x0 + x1) / 2, H / 2 - k * (y0 + y1) / 2).scale(k); };
    const pt = ev => { const r = cv.getBoundingClientRect(); return tr.invert([ev.clientX - r.left, ev.clientY - r.top]); };
    const pick = ev => { const [x, y] = pt(ev); let best = null, bd = 1e9;
      nodes.forEach(n => { if(roots.has(n.id)){ const p = pill[n.id]; if(Math.abs(x - n.x) <= p.w / 2 && Math.abs(y - n.y) <= p.h / 2){ best = n; bd = -1; } return; }
        const d = Math.hypot(n.x - x, n.y - y); if(d < rad(n.id) + 6 / tr.k && d < bd){ best = n; bd = d; } }); return best; };
    let hover = null, dragging = null, moved = false;
    sel.call(d3.drag().container(cv).subject(ev => { const n = pick(ev.sourceEvent); return n ? n : null; })
      .on("start", ev => { dragging = ev.subject; moved = false; if(!ev.active) sim.alphaTarget(0.3).restart(); ev.subject.fx = ev.subject.x; ev.subject.fy = ev.subject.y; })
      .on("drag", ev => { moved = true; const [x, y] = pt(ev.sourceEvent); ev.subject.fx = x; ev.subject.fy = y; })
      .on("end", ev => { if(!ev.active) sim.alphaTarget(0); ev.subject.fx = null; ev.subject.fy = null; const n = dragging; dragging = null; if(!moved && n) openNode(n); }))
      .call(zoom).on("dblclick.zoom", null);
    if(!S.gzoom) tr = fitT();
    sel.call(zoom.transform, tr);
    // 点普通问题出这一页的面板；点根问题的色块进这个话题的树
    let lastOpen = 0;
    function openNode(n){ if(Date.now() - lastOpen < 400) return; lastOpen = Date.now();
      if(roots.has(n.id)){ S.topic = g.nodes[n.id].topic; S.inTree = true; S.openQ = null; render(); toTop(); }
      else { S.openQ = n.id; render(); } }
    cv.addEventListener("click", ev => { const n = pick(ev); if(n) openNode(n); });
    cv.addEventListener("mousemove", ev => { if(dragging) return; const n = pick(ev); hover = n ? n.id : null; cv.style.cursor = n ? "pointer" : "grab"; });
    cv.addEventListener("mouseleave", () => { hover = null; });
    let css = {}, cssAt = 0;
    const readCss = () => { const s = getComputedStyle(host); ["--gbg","--gbg2","--fg","--line","--you","--accent"].forEach(k => { css[k] = s.getPropertyValue(k).trim() || "#888"; }); };
    const alpha = (c, a) => { if(c.startsWith("#")){ const h = c.length === 4 ? c.replace(/#(.)(.)(.)/, "#$1$1$2$2$3$3") : c; const v = parseInt(h.slice(1, 7), 16); return "rgba(" + (v >> 16 & 255) + "," + (v >> 8 & 255) + "," + (v & 255) + "," + a + ")"; } return c; };
    const ease = (v, to, sp) => v + (to - v) * sp;
    let raf = 0, alive = true;
    function curve(l){ ctx.moveTo(l.s.x, l.s.y); ctx.lineTo(l.t.x, l.t.y); }
    function frame(){
      if(!alive) return;
      raf = requestAnimationFrame(frame);
      if(!cv.isConnected) return;
      if(performance.now() - cssAt > 1000){ readCss(); cssAt = performance.now(); }
      const focus = S.gfocus, act = hover || null;
      nodes.forEach(n => { const on = act ? (n.id === act || (nb[act] && nb[act].has(n.id))) : false; n.hl = ease(n.hl, on ? 1 : 0, 0.18);
        const off = (act && !on) || (focus && g.nodes[n.id].topic !== focus); n.dim = ease(n.dim, off ? 1 : 0, 0.15); });
      L.forEach(l => { l.hl = ease(l.hl, act && (l.source === act || l.target === act) ? 1 : 0, 0.18); });
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const bg = ctx.createRadialGradient(W / 2, H / 2, 0, W / 2, H / 2, Math.max(W, H) * 0.75);
      bg.addColorStop(0, css["--gbg2"]); bg.addColorStop(1, css["--gbg"]);
      ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);
      ctx.setTransform(dpr * tr.k, 0, 0, dpr * tr.k, dpr * tr.x, dpr * tr.y);
      const lw = 1 / Math.sqrt(tr.k);
      L.forEach(l => { const d = Math.max(l.s.dim, l.t.dim);
        ctx.beginPath(); curve(l);
        ctx.strokeStyle = l.hl > 0.02 ? alpha(col(l.target), 0.3 + 0.6 * l.hl) : alpha(css["--fg"], 0.22 * (1 - d * 0.85));
        ctx.lineWidth = lw * (1 + l.hl * 0.8);
        ctx.stroke(); });
      const order = nodes.slice().sort((a, b) => (a.hl - a.dim) - (b.hl - b.dim));
      order.forEach(n => { const a = 1 - n.dim * 0.82;
        if(roots.has(n.id)){
          const p = pill[n.id], s = 1 + n.hl * 0.06, w = p.w * s, h = p.h * s, x = n.x - w / 2, y = n.y - h / 2;
          ctx.save(); ctx.shadowColor = alpha(col(n.id), 0.35 * a); ctx.shadowBlur = 14 + 10 * n.hl; ctx.shadowOffsetY = 3;
          ctx.beginPath(); ctx.roundRect(x, y, w, h, h / 2); ctx.fillStyle = alpha(col(n.id), a); ctx.fill(); ctx.restore();
          if(S.openQ === n.id){ ctx.lineWidth = 2 * lw; ctx.strokeStyle = alpha(css["--fg"], 0.9); ctx.beginPath(); ctx.roundRect(x - 3, y - 3, w + 6, h + 6, h / 2 + 3); ctx.stroke(); }
          ctx.font = "700 " + (14 * s) + "px 'Noto Sans SC','PingFang SC',sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
          ctx.fillStyle = "rgba(255,255,255," + a + ")"; ctx.fillText(rootLabel(n.id), n.x, n.y + 0.5);
          return; }
        const r = rad(n.id) * (1 + n.hl * 0.3);
        if(n.hl > 0.02){ ctx.beginPath(); ctx.arc(n.x, n.y, r + 5 * n.hl, 0, Math.PI * 2); ctx.fillStyle = alpha(col(n.id), 0.16 * n.hl); ctx.fill(); }
        ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
        ctx.fillStyle = n.hl > 0.02 ? alpha(col(n.id), (0.55 + 0.45 * n.hl) * a) : alpha(css["--fg"], 0.55 * a); ctx.fill();
        if(S.openQ === n.id){ ctx.lineWidth = 2 * lw; ctx.strokeStyle = alpha(col(n.id), 0.95); ctx.beginPath(); ctx.arc(n.x, n.y, r + 3, 0, Math.PI * 2); ctx.stroke(); } });
      ctx.textAlign = "center"; ctx.textBaseline = "top"; ctx.lineJoin = "round";
      const fadeN = Math.max(0, Math.min(1, (tr.k - 1) / 1.6));
      order.forEach(n => { if(roots.has(n.id)) return; const a = Math.max(fadeN, n.hl, S.openQ === n.id ? 1 : 0) * (1 - n.dim * 0.85);
        if(a < 0.03) return;
        const fs = 9 * (1 + n.hl * 0.1);
        ctx.font = (n.hl > 0.5 ? "600 " : "400 ") + fs + "px " + "'Noto Sans SC','PingFang SC',sans-serif";
        const y = n.y + rad(n.id) + 3;
        ctx.lineWidth = 3; ctx.strokeStyle = alpha(css["--gbg2"], 0.9 * a); ctx.strokeText(g.nodes[n.id].title, n.x, y);
        ctx.fillStyle = alpha(css["--fg"], (0.62 + 0.3 * n.hl) * a); ctx.fillText(g.nodes[n.id].title, n.x, y); });
    }
    readCss(); frame();
    const ro = new ResizeObserver(() => { const w = wrap.clientWidth; if(w && Math.abs(w - W) > 2){ size(); } }); ro.observe(wrap);
    // 图例：每个话题一个色块，点了进这个话题的树
    const legend = el("div",{class:"glegend"});
    const root = el("div",{class:"gbox"}, legend, wrap);
    function update(){
      legend.textContent = "";
      g.topics.forEach(t => { const n = ids.filter(id => g.nodes[id].topic === t.id).length;
        legend.append(el("button",{class:"gchip", title:"看这个话题的思维导图", onclick:() => { S.gfocus = null; S.topic = t.id; S.inTree = true; S.openQ = null; render(); toTop(); }},
          el("i",{style:"background:" + GCOL[tix[t.id] % 6]}), t.short || t.name, el("span",{class:"gcount"}, String(n)), el("span",{class:"garrow"}, "→"))); });
      legend.append(el("button",{class:"gchip ghost", onclick:() => sel.transition().duration(700).ease(d3.easeCubicOut).call(zoom.transform, fitT())}, "回到全图"));
      if(!raf && alive) frame();
      sim.alpha(Math.max(sim.alpha(), 0.02)).restart();
    }
    function destroy(){ alive = false; cancelAnimationFrame(raf); sim.stop(); ro.disconnect(); }
    return {sig, root, update, destroy};
  }

  // 一个话题的树：从左往右，卡片字自动换行、高度跟着内容走；和别的话题相关的问题，卡片底下写明连着哪个话题
  function treeCanvas(t){
    const NS = "http://www.w3.org/2000/svg", mk = (tag, at) => { const e = document.createElementNS(NS, tag); for(const k in at) e.setAttribute(k, at[k]); return e; };
    const CW = 300, GX = 80, GY = 22, g = G();
    const box = el("div",{class:"treebox"});
    const build = id => ({id, children: children(id).filter(k => node(k).topic === t.id).map(build)});
    const crossTopics = id => [...new Set(relatedOf(id).filter(r => node(r.id) && node(r.id).topic !== t.id).map(r => node(r.id).topic))].map(tid => (g.topics.find(x => x.id === tid) || {}).name).filter(Boolean);
    const card = (id, root) => {
      const c = el("div",{class:"tcard" + (root ? " root" : "") + (S.openQ === id ? " open" : ""), tabindex:"0", role:"button"},
        el("p",{class:"tq"}, node(id).title),
        viewLine(id) ? el("p",{class:"tview"}, viewLine(id)) : null);
      const ct = crossTopics(id);
      if(ct.length) c.append(el("p",{class:"tcross"}, "↔ 连着「" + ct.join("」「") + "」"));
      const openIt = () => { S.openQ = id; render(); };
      c.addEventListener("click", openIt); c.addEventListener("keydown", e => { if(e.key === "Enter"){ e.preventDefault(); openIt(); } });
      return c;
    };
    // 先把卡片放进一个看不见的地方量出高度，再按高度排树
    const h = d3.hierarchy(build(t.root));
    const meas = el("div",{class:"treemeasure"}); host.append(meas);
    h.each(nd => { nd.card = card(nd.data.id, nd.depth === 0); meas.append(nd.card); });
    h.each(nd => { nd.ch = nd.card.offsetHeight; });
    meas.remove();
    d3.tree().nodeSize([1, CW + GX]).separation((a, b) => (a.ch + b.ch) / 2 + (a.parent === b.parent ? GY : GY * 2))(h);
    let minX = Infinity, maxX = -Infinity, maxY = 0;
    h.each(nd => { minX = Math.min(minX, nd.x - nd.ch / 2); maxX = Math.max(maxX, nd.x + nd.ch / 2); maxY = Math.max(maxY, nd.y); });
    const pad = 24, W = maxY + CW + pad * 2, H = maxX - minX + pad * 2, oy = pad - minX;
    const stage = el("div",{class:"treestage", style:"width:" + W + "px;height:" + H + "px"});
    const svg = mk("svg", {width:W, height:H, class:"treelines"});
    h.links().forEach(l => { const s2 = l.source, d = l.target, x1 = pad + s2.y + CW, y1 = oy + s2.x, x2 = pad + d.y, y2 = oy + d.x, mx = (x1 + x2) / 2;
      svg.append(mk("path", {d:"M" + x1 + "," + y1 + " C" + mx + "," + y1 + " " + mx + "," + y2 + " " + x2 + "," + y2, class:"tl"})); });
    stage.append(svg);
    h.each(nd => { nd.card.style.left = (pad + nd.y) + "px"; nd.card.style.top = (oy + nd.x - nd.ch / 2) + "px"; stage.append(nd.card); });
    box.append(stage);
    const key = t.id, saved = S.scroll[key], rootY = oy + h.x;
    requestAnimationFrame(() => { if(saved){ box.scrollTop = saved[0]; box.scrollLeft = saved[1]; } else box.scrollTop = Math.max(0, rootY - box.clientHeight / 2); });
    box.addEventListener("scroll", () => { S.scroll[key] = [box.scrollTop, box.scrollLeft]; });
    return box;
  }

  // 问题面板：和审批台一样；去掉了要连审批台数据库的输入框，多一个在 Obsidian 里打开这一页
  function panel(id){
    const n = node(id), p = page(id) || {}, close = () => { S.openQ = null; render(); };
    const box = el("aside",{class:"panel", role:"dialog", "aria-label": n.title});
    box.append(el("div",{class:"pnav"}, el("button",{class:"linkbtn", onclick:close}, "× 关闭"),
      el("button",{class:"linkbtn", onclick:() => { close(); app.workspace.openLinkText(p.file || n.title, "", "tab"); }}, "在 Obsidian 里打开这一页"),
      n.level ? el("span",{class:"tag t-acc"}, n.level) : null));
    const anc = ancestors(id).filter(node);
    if(anc.length) box.append(el("div",{class:"path"}, ...anc.map(a => [el("button",{class:"linkbtn inline", onclick:() => { S.openQ = a; render(); }}, node(a).title), el("span",{class:"muted"}," › ")]).flat()));
    box.append(el("h2",{class:"qtitle"}, n.title));
    const now = (p.now || []).filter(Boolean);
    if(now.length) box.append(el("div",{class:"nowans"}, el("span",{class:"lab"}, "观点"), now.map(x => el("p",{class:"txt"}, x))));
    if((p.timeline||[]).length){
      box.append(el("p",{class:"glabel"}, "我的补充和不同看法"));
      box.append(el("div",{class:"tline"}, p.timeline.slice().reverse().map(e => el("div",{class:"tev"},
        el("span",{class:"when"}, e.head), el("p",{class:"v"}, e.view),
        [e.cause ? "起因：" + e.cause : "", e.evidence ? "证据：" + e.evidence : "", e.relation ? "和之前：" + e.relation : ""].filter(Boolean).map(m => el("p",{class:"meta"}, m))))));
    }
    const refs = (label, list, kid) => {
      if(!(list||[]).length) return;
      box.append(el("p",{class:"glabel"}, label + " · " + list.length + " 条"));
      list.forEach((r, i) => { const k = kid + i, show = S.more.has(k);
        box.append(el("div",{class:"ref"}, el("p",{class:"c"}, r.type === "方法" ? el("span",{class:"tag t-good", style:"margin-right:6px"},"方法") : null, r.claim || r.quote),
          r.context ? el("p",{class:"ctx"}, el("b",null,"背景："), r.context) : null,
          r.examples ? el("ul",{class:"ctx"}, r.examples.split("；").filter(Boolean).map(x => el("li",null, el("b",null,"例子："), x))) : null,
          el("p",{class:"src"}, r.occasion || "", r.quote ? [" · ", el("button",{class:"linkbtn inline", onclick:() => { show ? S.more.delete(k) : S.more.add(k); render(); }}, show ? "收起原文" : "看原文")] : null),
          show ? el("div",{class:"quote"}, r.quote.split("／").map(x => el("p",null, x.trim())), el("p",{class:"qsrc"}, r.source || "")) : null)); });
    };
    const voices = p.voices || [];
    voices.forEach((v, vi) => refs(v.who + "怎么说", v.items, "v" + vi + ":" + id + ":"));
    if((p.open||[]).length) box.append(el("div",null, el("p",{class:"glabel"}, "还没想清楚的"), el("ul",{class:"small"}, p.open.map(x => el("li",null,x)))));
    const kids = children(id).filter(k => node(k).topic === n.topic);
    if(kids.length) box.append(el("div",null, el("p",{class:"glabel"}, "往下想"), el("div",{class:"chips"}, kids.map(k => el("button",{class:"chip", onclick:() => { S.openQ = k; render(); }}, node(k).title)))));
    const rel = relatedOf(id).filter(r => node(r.id));
    if(rel.length) box.append(el("div",null, el("p",{class:"glabel"}, "相关的问题"), el("div",{class:"chips"}, rel.map(r => el("button",{class:"chip", onclick:() => { S.topic = node(r.id).topic; S.inTree = true; S.openQ = r.id; render(); }}, node(r.id).title, (r.type || r.why) ? el("span",{class:"why"}, (r.type ? r.type + "：" : "") + (r.why || "")) : null)))));
    return el("div",{class:"scrim", onclick:e => { if(e.target === e.currentTarget) close(); }}, box);
  }

  // ---------- 渲染 ----------
  function render(){
    const sc = scroller(), y = sc ? sc.scrollTop : 0;
    host.textContent = "";
    const main = el("div",{class:"wrap"}); host.append(main);
    pageThink(main);
    // 面板盖在整个 Obsidian 窗口上（和审批台一样从右边出来）
    if(S.overlay){ S.overlay.remove(); S.overlay = null; }
    const g = G();
    const ov = S.openRel && g ? relPanel(g, S.openRel) : (S.openQ && node(S.openQ) ? panel(S.openQ) : null);
    if(ov){ S.overlay = el("div",{class:"tmap tmap-overlay"}, ov); document.body.append(S.overlay); }
    if(sc) sc.scrollTop = y;
  }
  const onKey = e => { if(e.key === "Escape" && S.overlay){ S.openQ = null; S.openRel = null; render(); } };
  document.addEventListener("keydown", onKey);

  return {
    async reload(){ S.thinking = await plugin.getData(); render(); },
    destroy(){ document.removeEventListener("keydown", onKey); if(S.gv) S.gv.destroy(); if(S.overlay) S.overlay.remove(); S.overlay = null; }
  };
}

class MapView extends obsidian.FileView {
  constructor(leaf, plugin){ super(leaf); this.plugin = plugin; this.map = null; }
  getViewType(){ return VIEW; }
  getDisplayText(){ return this.file ? this.file.basename : "我的思考 关系图"; }
  getIcon(){ return "git-fork"; }
  canAcceptExtension(ext){ return ext === "thinkmap"; }
  async onLoadFile(file){
    this.contentEl.empty(); this.contentEl.addClass("tmap-host");
    const host = this.contentEl.createDiv({cls:"tmap"});
    this.map = createMap(this.plugin, host); this.plugin.maps.add(this.map);
    await this.map.reload();
  }
  async onUnloadFile(file){ if(this.map){ this.plugin.maps.delete(this.map); this.map.destroy(); this.map = null; } this.contentEl.empty(); }
}

module.exports = class ThinkingMapPlugin extends obsidian.Plugin {
  async onload(){
    this.maps = new Set(); this.data = null;
    try{ this.d3 = await this.loadD3(); }catch(e){ console.error("我的思考图：d3 没加载出来", e); new obsidian.Notice("我的思考图：d3 没加载出来"); }
    this.registerView(VIEW, leaf => new MapView(leaf, this));
    this.registerExtensions(["thinkmap"], VIEW);
    // 导出脚本重写数据时自动重画（等写完再读）
    const refresh = obsidian.debounce(() => { this.data = null; this.maps.forEach(m => m.reload()); }, 1500, true);
    const watch = f => { if(f && f.path && f.path.startsWith(DIR + "/")) refresh(); };
    this.registerEvent(this.app.vault.on("modify", watch));
    this.registerEvent(this.app.vault.on("create", watch));
    this.registerEvent(this.app.vault.on("delete", watch));
  }
  onunload(){ this.maps.forEach(m => m.destroy()); this.maps.clear(); }
  async loadD3(){
    const src = await this.app.vault.adapter.read(this.manifest.dir + "/d3.min.js");
    const module = {exports:{}};
    new Function("module", "exports", src)(module, module.exports);
    return module.exports;
  }
  async getData(){
    if(this.data) return this.data;
    const a = this.app.vault.adapter, thinking = {};
    try{ thinking.graph = JSON.parse(await a.read(DIR + "/graph.json")); }
    catch(e){ console.error("我的思考图：读不到 graph.json", e); return this.lastData || {}; }
    await Promise.all(Object.keys(thinking.graph.nodes || {}).map(async id => { try{ thinking[id] = JSON.parse(await a.read(DIR + "/" + id + ".json")); }catch(e){} }));
    this.data = this.lastData = thinking;
    return thinking;
  }
};
