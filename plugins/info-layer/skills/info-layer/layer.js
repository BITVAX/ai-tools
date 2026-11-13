(title, items) => {
    ['tvx-layer', 'tvx-layer-btn'].forEach(id => document.getElementById(id)?.remove());
    const layer = document.createElement('div');
    layer.id = 'tvx-layer';
    layer.style.cssText = 'position:fixed;inset:0;z-index:2147483000;pointer-events:none;';
    document.body.appendChild(layer);
    const legend = document.createElement('div');
    legend.style.cssText = 'position:fixed;top:64px;right:14px;width:400px;max-height:75vh;overflow:auto;background:rgba(255,255,255,.97);border:2px solid #222;border-radius:10px;padding:10px 14px;font:13px/1.45 system-ui,sans-serif;color:#111;box-shadow:0 6px 22px rgba(0,0,0,.3);pointer-events:auto;';
    legend.innerHTML = '<div class="tvx-handle" title="Arrastra para mover la leyenda" style="font-weight:700;font-size:14px;margin:-10px -14px 6px;padding:8px 14px;cursor:move;user-select:none;background:#f1f3f5;border-bottom:1px solid #ced4da;border-radius:8px 8px 0 0">⠿ ' + title + '</div>' + items.map(it =>
      '<div style="display:flex;gap:8px;margin:8px 0;align-items:flex-start"><span style="flex:none;width:24px;height:24px;border-radius:50%;background:' + it.color + ';color:#fff;font-weight:700;display:flex;align-items:center;justify-content:center">' + it.n + '</span><div><b>' + it.title + '</b><br>' + it.text + '</div></div>').join('');
    layer.appendChild(legend);
    legend.querySelector('.tvx-handle').addEventListener('pointerdown', ev => {
      if (ev.button !== 0) return;
      ev.preventDefault();
      const r = legend.getBoundingClientRect();
      const dx = ev.clientX - r.left, dy = ev.clientY - r.top;
      const move = e => {
        legend.style.left = Math.min(Math.max(0, e.clientX - dx), window.innerWidth - 60) + 'px';
        legend.style.top = Math.min(Math.max(0, e.clientY - dy), window.innerHeight - 30) + 'px';
        legend.style.right = 'auto';
      };
      const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); };
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', up);
    });
    const marks = items.map(it => {
      const box = document.createElement('div');
      box.style.cssText = 'position:fixed;border:3px solid ' + it.color + ';border-radius:6px;box-shadow:0 0 0 3px ' + it.color + '33;display:none;';
      const badge = document.createElement('div');
      badge.textContent = it.n;
      badge.style.cssText = 'position:fixed;width:24px;height:24px;border-radius:50%;background:' + it.color + ';color:#fff;font:700 13px system-ui;display:none;align-items:center;justify-content:center;box-shadow:0 2px 6px rgba(0,0,0,.4);';
      layer.appendChild(box); layer.appendChild(badge);
      return {it, box, badge};
    });
    const place = () => marks.forEach(({it, box, badge}) => {
      const el = it.target();
      if (!el) { box.style.display = 'none'; badge.style.display = 'none'; return; }
      const r = el.getBoundingClientRect();
      Object.assign(box.style, {display: 'block', left: (r.left - 4) + 'px', top: (r.top - 4) + 'px', width: (r.width + 8) + 'px', height: (r.height + 8) + 'px'});
      Object.assign(badge.style, {display: 'flex', left: (r.left - 16) + 'px', top: (r.top - 16) + 'px'});
    });
    clearInterval(window.__tvxTimer); window.__tvxTimer = setInterval(place, 250); place();
    const btn = document.createElement('button');
    btn.id = 'tvx-layer-btn';
    btn.textContent = 'Capa de información: ON';
    btn.style.cssText = 'position:fixed;right:14px;bottom:14px;z-index:2147483001;padding:8px 14px;border-radius:20px;border:2px solid #222;background:#ffd43b;font:700 13px system-ui;cursor:pointer;box-shadow:0 4px 12px rgba(0,0,0,.3);pointer-events:auto;';
    btn.onclick = () => { const on = layer.style.display !== 'none'; layer.style.display = on ? 'none' : 'block'; btn.textContent = 'Capa de información: ' + (on ? 'OFF' : 'ON'); btn.style.background = on ? '#dee2e6' : '#ffd43b'; };
    document.body.appendChild(btn);
    return marks.map(m => [m.it.n, !!m.it.target()]);
  }
