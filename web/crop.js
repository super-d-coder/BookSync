/* 裁剪模块（独立、可替换 —— 任务书 §二·3）。
 * 契约只有一个函数：
 *   CropBox.mount(container, imgFile) -> Promise<{getBlob(): Promise<Blob>, destroy()}>
 * 内部实现（纯 canvas 拖拽框）以后可整体换成 cropperjs / 自动框格，页面不用改。
 */
const CropBox = (() => {
  async function mount(container, file) {
    const url = URL.createObjectURL(file);
    const img = new Image();
    await new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; img.src = url; });

    const wrap = document.createElement('div');
    wrap.style.cssText = 'position:relative;touch-action:none;user-select:none;max-width:100%';
    const canvas = document.createElement('canvas');
    const maxW = Math.min(container.clientWidth || 360, 720);
    const scale = maxW / img.width;
    canvas.width = maxW;
    canvas.height = Math.round(img.height * scale);
    canvas.style.cssText = 'width:100%;display:block;border-radius:8px';
    wrap.appendChild(canvas);
    container.innerHTML = '';
    container.appendChild(wrap);
    const ctx = canvas.getContext('2d');

    // 初始框：中间 80%
    let box = { x: canvas.width * .1, y: canvas.height * .1,
                w: canvas.width * .8, h: canvas.height * .8 };
    const HANDLE = 22;

    function draw() {
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      ctx.fillStyle = 'rgba(0,0,0,.45)';
      ctx.fillRect(0, 0, canvas.width, box.y);
      ctx.fillRect(0, box.y + box.h, canvas.width, canvas.height - box.y - box.h);
      ctx.fillRect(0, box.y, box.x, box.h);
      ctx.fillRect(box.x + box.w, box.y, canvas.width - box.x - box.w, box.h);
      ctx.strokeStyle = '#2ea043'; ctx.lineWidth = 2;
      ctx.strokeRect(box.x, box.y, box.w, box.h);
      ctx.fillStyle = '#2ea043';
      for (const [hx, hy] of corners())
        ctx.fillRect(hx - HANDLE / 2, hy - HANDLE / 2, HANDLE, HANDLE);
    }
    function corners() {
      return [[box.x, box.y], [box.x + box.w, box.y],
              [box.x, box.y + box.h], [box.x + box.w, box.y + box.h]];
    }
    draw();

    let drag = null;
    function pos(e) {
      const r = canvas.getBoundingClientRect();
      const t = e.touches ? e.touches[0] : e;
      return { x: (t.clientX - r.left) * canvas.width / r.width,
               y: (t.clientY - r.top) * canvas.height / r.height };
    }
    function down(e) {
      const p = pos(e);
      const cs = corners();
      for (let i = 0; i < 4; i++)
        if (Math.abs(p.x - cs[i][0]) < HANDLE && Math.abs(p.y - cs[i][1]) < HANDLE)
          { drag = { corner: i, p }; e.preventDefault(); return; }
      if (p.x > box.x && p.x < box.x + box.w && p.y > box.y && p.y < box.y + box.h)
        { drag = { move: true, p }; e.preventDefault(); }
    }
    function move(e) {
      if (!drag) return;
      const p = pos(e); e.preventDefault();
      const dx = p.x - drag.p.x, dy = p.y - drag.p.y; drag.p = p;
      if (drag.move) {
        box.x = Math.max(0, Math.min(canvas.width - box.w, box.x + dx));
        box.y = Math.max(0, Math.min(canvas.height - box.h, box.y + dy));
      } else {
        if (drag.corner % 2 === 0) { box.x += dx; box.w -= dx; } else { box.w += dx; }
        if (drag.corner < 2) { box.y += dy; box.h -= dy; } else { box.h += dy; }
        box.w = Math.max(40, box.w); box.h = Math.max(40, box.h);
      }
      draw();
    }
    const up = () => { drag = null; };
    canvas.addEventListener('mousedown', down);
    canvas.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
    canvas.addEventListener('touchstart', down, { passive: false });
    canvas.addEventListener('touchmove', move, { passive: false });
    canvas.addEventListener('touchend', up);

    return {
      getBlob() {
        // 不缩放不压缩（前端义务：归一化是后端的事），从原图坐标裁
        const out = document.createElement('canvas');
        out.width = Math.round(box.w / scale);
        out.height = Math.round(box.h / scale);
        out.getContext('2d').drawImage(img,
          Math.round(box.x / scale), Math.round(box.y / scale),
          out.width, out.height, 0, 0, out.width, out.height);
        return new Promise(ok => out.toBlob(ok, 'image/jpeg', 0.95));
      },
      destroy() { URL.revokeObjectURL(url); container.innerHTML = ''; }
    };
  }
  return { mount };
})();
