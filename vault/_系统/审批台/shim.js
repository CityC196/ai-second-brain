/* 审批台本地版的数据层：在页面里提供 window.claude.use("db") 和 use("dictation")，
   接口和审批台页面用到的一样，数据走本机的 server.py（/api/...）。
   - db.collection(名).limit(n).onSnapshot(cb, errCb)：约 3 秒查一次，文档没变就不回调。
   - db.collection(名).doc(编号).set(对象) / .update(改动) / .get() / .delete()。
   - 听写用浏览器自带的语音识别（中文）；浏览器不支持就返回 null。 */
(function(){
  const POLL = 3000;
  const enc = id => encodeURIComponent(id);

  async function call(method, path, body){
    const r = await fetch("api/" + path, {method, cache:"no-store", credentials:"same-origin",
      headers: body === undefined ? {} : {"Content-Type":"application/json"},
      body: body === undefined ? undefined : JSON.stringify(body)});
    if(!r.ok){ let msg = "HTTP " + r.status; try{ msg = (await r.json()).error || msg; }catch(e){} throw Object.assign(new Error(msg), {code:r.status}); }
    return r.json();
  }

  // ---------- 轮询：同一个集合、同一个 limit 共用一个 ----------
  const pollers = {};
  function poller(name, lim){
    const key = name + "|" + (lim == null ? "" : lim);
    if(pollers[key]) return pollers[key];
    const p = {subs:new Set(), etag:null, text:null, timer:null, busy:false, again:false, down:false};
    p.tick = async () => {
      if(p.busy){ p.again = true; return; }
      p.busy = true; p.again = false;
      try{
        const r = await fetch("api/" + enc(name) + (lim == null ? "" : "?limit=" + lim), {cache:"no-store", credentials:"same-origin", headers:p.etag ? {"If-None-Match":p.etag} : {}});
        if(r.status === 304){ p.down = false; return; }
        if(!r.ok) throw new Error("HTTP " + r.status);
        p.etag = r.headers.get("ETag");
        const text = await r.text();
        p.down = false;
        if(text === p.text) return;
        p.text = text;
        p.subs.forEach(s => s.emit(text));
      }catch(e){
        if(!p.down){ p.down = true; p.subs.forEach(s => s.fail(e)); }
      }finally{ p.busy = false; if(p.again) p.tick(); }
    };
    p.start = () => { if(!p.timer){ p.timer = setInterval(() => { if(!document.hidden) p.tick(); }, POLL); } };
    p.stop = () => { clearInterval(p.timer); p.timer = null; delete pollers[key]; };
    pollers[key] = p;
    return p;
  }
  // 写完马上刷新这个集合，页面不用等下一轮
  const refresh = name => Object.keys(pollers).forEach(k => { if(k.split("|")[0] === name) pollers[k].tick(); });
  document.addEventListener("visibilitychange", () => { if(!document.hidden) Object.values(pollers).forEach(p => p.tick()); });

  function snapshot(text){
    const docs = (JSON.parse(text).docs || []).map(d => ({id:d.id, exists:true, ref:null, data:() => JSON.parse(JSON.stringify(d.data))}));
    return {docs, size:docs.length, empty:!docs.length, forEach:f => docs.forEach(f)};
  }

  function Doc(col, id){
    const path = enc(col) + "/" + enc(id);
    const done = r => { refresh(col); return r; };
    return {
      id,
      set(obj, opts){ return (opts && opts.merge ? call("PATCH", path, obj) : call("PUT", path, obj)).then(done).then(() => undefined); },
      update(delta){ return call("PATCH", path, delta).then(done).then(() => undefined); },
      delete(){ return call("DELETE", path).then(done).then(() => undefined); },
      get(){ return call("GET", path).then(r => ({id, exists:true, data:() => r.data}), e => { if(e.code === 404) return {id, exists:false, data:() => undefined}; throw e; }); }
    };
  }

  function Collection(name, lim){
    return {
      limit(n){ return Collection(name, n); },
      doc(id){ return Doc(name, id == null ? Date.now().toString(36) + Math.random().toString(36).slice(2, 10) : String(id)); },
      add(obj){ const d = this.doc(); return d.set(obj).then(() => d); },
      get(){ return fetch("api/" + enc(name) + (lim == null ? "" : "?limit=" + lim), {cache:"no-store", credentials:"same-origin"})
        .then(r => { if(!r.ok) throw new Error("HTTP " + r.status); return r.text(); }).then(snapshot); },
      onSnapshot(cb, errCb){
        const p = poller(name, lim);
        const sub = {emit:text => { try{ cb(snapshot(text)); }catch(e){ console.error(e); } }, fail:e => { if(errCb) try{ errCb(e); }catch(x){ console.error(x); } }};
        p.subs.add(sub);
        if(p.text != null) setTimeout(() => sub.emit(p.text), 0); else p.tick();
        p.start();
        return () => { p.subs.delete(sub); if(!p.subs.size) p.stop(); };
      }
    };
  }

  const db = {collection:name => Collection(name, null)};

  // ---------- 听写 ----------
  function dictation(){
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if(!SR) return null;
    const on = {partial:new Set(), final:new Set(), state:new Set()};
    const emit = (k, v) => on[k].forEach(f => { try{ f(v); }catch(e){ console.error(e); } });
    const sub = k => f => { on[k].add(f); return () => on[k].delete(f); };
    let rec = null, state = "idle";
    const setState = s => { if(s !== state){ state = s; emit("state", {state:s}); } };
    return {
      onPartial:sub("partial"), onFinal:sub("final"), onState:sub("state"),
      get state(){ return state; },
      start(){
        return new Promise((resolve, reject) => {
          if(rec){ resolve(); return; }
          const r = new SR(); rec = r;
          r.lang = "zh-CN"; r.continuous = true; r.interimResults = true;
          let started = false;
          r.onstart = () => { started = true; setState("listening"); resolve(); };
          r.onresult = ev => {
            let partial = "";
            for(let i = ev.resultIndex; i < ev.results.length; i++){
              const res = ev.results[i], t = res[0] ? res[0].transcript : "";
              if(res.isFinal){ if(t) emit("final", {text:t}); } else partial += t;
            }
            emit("partial", {text:partial});
          };
          r.onerror = ev => {
            const code = ev.error === "not-allowed" || ev.error === "service-not-allowed" ? "not_granted" : ev.error;
            if(!started) reject({code, message:ev.error});
          };
          r.onend = () => { if(rec === r) rec = null; if(!started) reject({code:"ended"}); setState("idle"); };
          try{ r.start(); }catch(e){ rec = null; reject({code:"failed", message:String(e)}); }
        });
      },
      stop(){ if(rec) try{ rec.stop(); }catch(e){} return Promise.resolve(); }
    };
  }

  // ---------- 入口 ----------
  async function use(what){
    if(what === "db"){
      try{ const r = await fetch("api/config", {cache:"no-store", credentials:"same-origin"}); return r.ok ? db : null; }catch(e){ return null; }
    }
    if(what === "dictation") return dictation();
    return null;
  }
  window.claude = Object.assign(window.claude || {}, {use});
})();
