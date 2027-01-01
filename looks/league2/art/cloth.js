/* CBL Look 2's cloth. Any team's colour is dyed into pictures of real-looking jersey mesh, and any logo is sewn onto it, here in the page, so a
   team from another league, a changed colour or tonight's special jersey gets the same treatment as the nine. Both of the look's pages use this. */
const Cloth = (() => {
    const ART = '/brand/art/';
    const LIN = Float32Array.from({length: 256}, (_, i) => (i /= 255) <= .04045 ? i / 12.92 : ((i + .055) / 1.055) ** 2.4);
    const BACK = Uint8ClampedArray.from({length: 4097}, (_, i) => 255 * ((i /= 4096) <= .0031308 ? i * 12.92 : 1.055 * i ** (1 / 2.4) - .055));
    const srgb = v => BACK[v <= 0 ? 0 : v >= 1 ? 4096 : v * 4096 | 0], clamp = (v, a = 0, b = 1) => v < a ? a : v > b ? b : v;
    const made = {};
    const once = (key, make) => made[key] ||= make().catch(e => { setTimeout(() => delete made[key], 10000); throw e; });        // one that failed is tried again later
    const picture = src => once('p ' + src, async () => { const i = new Image(); i.src = src; await i.decode(); return i; });
    function paper(w, h) { const c = document.createElement('canvas'); c.width = w; c.height = h; return c.getContext('2d', {willReadFrequently: true}); }
    function address(pen) { return new Promise((yes, no) => pen.canvas.toBlob(b => b ? yes(URL.createObjectURL(b)) : no(new Error('no picture')), 'image/png')); }

    /* A team's colour as cloth: dark enough for white words, and never so dark that it is lost beside the frame */
    const shades = {};
    function shade(hex) {
        const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex || '');
        if (!m) return '#4a4d55';
        if (shades[hex]) return shades[hex];
        let c = m.slice(1).map(h => parseInt(h, 16));
        const seen = c => .2126 * LIN[c[0] | 0] + .7152 * LIN[c[1] | 0] + .0722 * LIN[c[2] | 0], grey = Math.max(...c) - Math.min(...c) < 14;
        for (let i = 0; i < 80 && seen(c) > .17; i++) c = c.map(v => v * .97);
        for (let i = 0; i < 80 && (seen(c) < (grey ? .04 : .022) || !grey && Math.max(...c) < 92); i++) c = c.map(v => Math.min(255, v + (grey ? 3 : .8 + v * .04)));
        for (let i = 0; i < 20 && c[0] > 90 && c[1] + c[2] < c[0] * .6 && seen(c) < .078; i++) c = c.map(v => v * 1.02 + .8);          // a dark red looks brown on camera
        c = c.map(v => Math.max(v, Math.max(...c) * .11));          // no dye is as pure as a screen's red
        return shades[hex] = '#' + c.map(v => Math.round(v).toString(16).padStart(2, '0')).join('');
    }

    /* How far each spot inside a shape is from its edge, and how far each spot outside is from it */
    function far(on, w, h) {
        const d = new Float32Array(w * h), n = Math.max(w, h), f = new Float32Array(n), v = new Int32Array(n), z = new Float32Array(n + 1);
        const line = (from, step, len) => {
            let k = 0; v[0] = 0; z[0] = -1e9; z[1] = 1e9;
            for (let q = 0; q < len; q++) f[q] = d[from + q * step];
            for (let q = 1; q < len; q++) { let s; while ((s = (f[q] + q * q - f[v[k]] - v[k] * v[k]) / (2 * q - 2 * v[k])) <= z[k]) k--; v[++k] = q; z[k] = s; z[k + 1] = 1e9; }
            for (let q = 0, k = 0; q < len; q++) { while (z[k + 1] < q) k++; d[from + q * step] = (q - v[k]) ** 2 + f[v[k]]; }
        };
        for (let i = 0; i < d.length; i++) d[i] = on(i) ? 1e7 : 0;
        for (let x = 0; x < w; x++) line(x, w, h);
        for (let y = 0; y < h; y++) line(y * w, 1, w);
        for (let i = 0; i < d.length; i++) d[i] = Math.sqrt(d[i]);
        return d;
    }
    function soften(a, w, h, by) {
        const r = Math.ceil(by * 2.5), k = Array.from({length: 2 * r + 1}, (_, i) => Math.exp(-((i - r) ** 2) / 2 / by / by)), sum = k.reduce((x, y) => x + y), b = new Float32Array(a.length), c = new Float32Array(a.length);
        for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { let t = 0; for (let i = -r; i <= r; i++) t += k[i + r] * a[y * w + clamp(x + i, 0, w - 1)]; b[y * w + x] = t / sum; }
        for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { let t = 0; for (let i = -r; i <= r; i++) t += k[i + r] * b[clamp(y + i, 0, h - 1) * w + x]; c[y * w + x] = t / sum; }
        return c;
    }
    /* A picture without its see-through border, no more than `most` across or down */
    function trimmed(image, mostW, mostH = mostW, room = 0) {
        const w = Math.min(640, image.naturalWidth || 640), h = Math.max(1, Math.round(w * (image.naturalHeight || 1) / (image.naturalWidth || 1))), pen = paper(w, h);
        pen.drawImage(image, 0, 0, w, h);
        const d = pen.getImageData(0, 0, w, h).data;
        let x0 = w, y0 = h, x1 = 0, y1 = 0;
        for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (d[(y * w + x) * 4 + 3] > 24) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
        if (x1 < x0) return null;
        const fx = (image.naturalWidth || w) / w, sw = x1 - x0 + 1, sh = y1 - y0 + 1, s = Math.min(mostW / sw, mostH / sh), W = Math.max(1, Math.round(sw * s)), H = Math.max(1, Math.round(sh * s)), out = paper(W + room * 2, H + room * 2);
        out.imageSmoothingQuality = 'high';
        out.drawImage(image, x0 * fx, y0 * fx, sw * fx, sh * fx, room, room, W, H);
        return out;
    }

    /* A logo as a sewn patch: thread laid across it, and a tight edge that catches the light. K: pixels to a stitch. on: the colour it sits on */
    function sew(image, size, K, on) {
        const room = Math.ceil(K * 2.4), pen = trimmed(image, size, size, room);
        if (!pen) return null;
        const w = pen.canvas.width, h = pen.canvas.height, all = pen.getImageData(0, 0, w, h), d = all.data;
        /* One whose own edge would be lost on this cloth gets a white one */
        const cloth = parseInt(on.slice(1), 16), C = [cloth >> 16, cloth >> 8 & 255, cloth & 255].map(v => LIN[v]), lum = .2126 * C[0] + .7152 * C[1] + .0722 * C[2];
        const off = far(i => d[i * 4 + 3] < 128, w, h), inside = far(i => d[i * 4 + 3] >= 128, w, h);
        let rim = 0, close = 0;
        for (let i = 0; i < off.length; i++) if (inside[i] > K * .4 && inside[i] < K * 1.5) { rim++; const l = .2126 * LIN[d[i * 4]] + .7152 * LIN[d[i * 4 + 1]] + .0722 * LIN[d[i * 4 + 2]]; if ((Math.max(l, lum) + .05) / (Math.min(l, lum) + .05) < 1.7) close++; }
        if (rim && close / rim > .6) {
            const wide = 1.7 * K;
            for (let i = 0; i < off.length; i++) { const a = d[i * 4 + 3] / 255, o = clamp(wide - off[i] + .5); for (let k = 0; k < 3; k++) d[i * 4 + k] = d[i * 4 + k] * a + 250 * (1 - a); d[i * 4 + 3] = 255 * Math.max(a, o); }
        }
        const inn = far(i => d[i * 4 + 3] >= 128, w, h), smooth = soften(inn, w, h, K * .5), z = new Float32Array(w * h);
        for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
            const i = y * w + x, n = inn[i] / K;
            if (!n) continue;
            const gx = smooth[i + (x < w - 1 ? 1 : 0)] - smooth[i - (x ? 1 : 0)], gy = smooth[i + (y < h - 1 ? w : 0)] - smooth[i - (y ? w : 0)], t = Math.atan2(gy, gx), px = x / K, py = y / K;
            const e = clamp((1.7 - n) / .35), fill = .5 + .5 * Math.cos(2 * Math.PI * (px * .8 + py * .6) / .86), edge = .5 + .5 * Math.cos(2 * Math.PI * (-Math.sin(t) * px + Math.cos(t) * py) / .8);
            z[i] = Math.sqrt(clamp(n / .55)) * (.95 + .28 * Math.exp(-(((n - .95) / .6) ** 2))) + .17 * (fill * (1 - e) + edge * e);
        }
        for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
            const i = y * w + x;
            if (!d[i * 4 + 3]) continue;
            const gx = (z[i + (x < w - 1 ? 1 : 0)] - z[i - (x ? 1 : 0)]) * K / 2, gy = (z[i + (y < h - 1 ? w : 0)] - z[i - (y ? w : 0)]) * K / 2, l = clamp((gx * .45 + gy * .6 + .66) / Math.sqrt(1 + gx * gx + gy * gy), .04, 1) * 1.5;
            for (let k = 0; k < 3; k++) d[i * 4 + k] = srgb(LIN[d[i * 4 + k]] * .95 * l + .012 * l);
        }
        pen.putImageData(all, 0, 0);
        return pen;
    }
    /* Its address, for an <img>. Kept, so each logo is only sewn once on each colour */
    const patch = (src, colour) => once(`s ${src} ${colour}`, async () => { const p = sew(await picture(src), 460, 4, shade(colour)); return p ? address(p) : src; });

    /* One of the scorebug's pieces of cloth in a team's colour. art: a picture of it lit white, over the same lit black. A logo is sewn on it at
       mark = [middle across, middle down, size], or pressed into it. Everything is in the scorebug's own pixels, at three to one. */
    const K = 3;
    const piece = (art, colour, src, mark, pressed) => once(`c ${art} ${colour} ${src}`, async () => {
        const both = await picture(ART + art), w = both.naturalWidth, h = both.naturalHeight / 2, pen = paper(w, h * 2);
        pen.drawImage(both, 0, 0);
        const g = pen.getImageData(0, 0, w, h), k = pen.getImageData(0, h, w, h).data, d = g.data, on = shade(colour), n = parseInt(on.slice(1), 16), C = [n >> 16, n >> 8 & 255, n & 255].map(v => LIN[v] * 2.1);
        let image = null;
        try { image = src ? await picture(src) : null; } catch { /* the cloth goes on without it */ }
        const X = image && mark ? mark.map(v => v * K) : null, logo = X && (pressed ? trimmed(image, X[2], X[3] || X[2]) : sew(image, X[2], K, on)), lw = logo ? logo.canvas.width : 0, lh = logo ? logo.canvas.height : 0;
        const ox = logo ? Math.round(X[0] - lw / 2) : 0, oy = logo ? Math.round(X[1] - lh / 2) : 0;
        let dent = null;
        if (logo) {
            const L = logo.getImageData(0, 0, lw, lh).data, a = new Float32Array(w * h), f = new Float32Array(w * h);
            for (let y = Math.max(0, -oy); y < lh && y + oy < h; y++) for (let x = Math.max(0, -ox); x < lw && x + ox < w; x++) { const i = (y * lw + x) * 4, j = (y + oy) * w + x + ox; a[j] = L[i + 3] / 255; f[j] = .299 * LIN[L[i]] + .587 * LIN[L[i + 1]] + .114 * LIN[L[i + 2]]; }
            dent = new Float32Array(w * h);
            if (pressed) { const deep = soften(a.map((v, i) => v * (.35 + .65 * Math.sqrt(f[i]))), w, h, K * .5); for (let y = 1; y < h - 1; y++) for (let x = 1; x < w - 1; x++) { const i = y * w + x; dent[i] = (1 + a[i] * (.62 * Math.sqrt(f[i]) - .3)) * clamp(1 - ((deep[i + 1] - deep[i - 1]) * .45 + (deep[i + w] - deep[i - w]) * .6) * K * .5, .3, 1.7); } }
            else { const near = soften(a, w, h, K * 1.1); for (let i = 0; i < a.length; i++) dent[i] = 1 - .5 * clamp(near[i] * 1.3 - a[i]); }
        }
        for (let i = 0; i < w * h; i++) { const q = dent && dent[i] ? dent[i] : 1; for (let c = 0; c < 3; c++) { const low = LIN[k[i * 4 + c]]; d[i * 4 + c] = srgb(low + Math.max(0, LIN[d[i * 4 + c]] - low) * C[c] * q); } }
        pen.canvas.height = h;
        pen.putImageData(g, 0, 0);
        if (logo && !pressed) pen.drawImage(logo.canvas, ox, oy);
        return address(pen);
    });
    return {shade, patch, piece, picture};
})();
