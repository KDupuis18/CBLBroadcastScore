/* The posts for after the game: the final score and the player of the game. Each is drawn on a canvas in one of three shapes,
   in the lettering and colours of the graphic look that is on. art has the pictures, already loaded; g is the game summary. */
const SHAPES = {
    // title and photo and the rest are where things go. A story keeps clear of what Instagram puts over the top and bottom
    post: {w: 1080, h: 1350, net: [60, 50, 330, 160], split: 700, final: {title: [60, 200, 200], photo: [330, 70, 1130, 880], who: [60, 786, 'left'], bars: [60, 1020, 850, 130], arms: 1172, foot: 1290},
        star: {title: [60, 200, 118], photo: [300, 70, 1130, 960], name: [60, 700, 960], boxes: [60, 1020, 970, 128], score: 1168, foot: 1290}},
    story: {w: 1080, h: 1920, net: [60, 250, 330, 360], split: 760, final: {title: [60, 400, 220], photo: [290, 260, 1170, 1190], who: [60, 1096, 'left'], bars: [60, 1020, 1160, 134], arms: 1486, foot: 1600},
        star: {title: [60, 400, 128], photo: [250, 260, 1180, 1270], name: [60, 990, 960], boxes: [60, 1020, 1270, 134], score: 1480, foot: 1600}},
    wide: {w: 1600, h: 900, net: [60, 44, 330, 154], split: 1080, final: {title: [60, 178, 190], photo: [840, 40, 1610, 900], who: [1545, 800, 'right'], bars: [60, 860, 420, 128], arms: 712, foot: 838},
        star: {title: [420, 44, 62], photo: [820, 40, 1620, 900], name: [60, 210, 800], boxes: [60, 860, 500, 120], score: 646, foot: 838}},
};
const AFTER = (() => {
    const LOOKS = {
        barnstormers: {font: 'Post', trim: '#ecd3a0', round: 4},
        league: {font: 'League', weight: 800, trim: '#f8f4ea', round: 16},
        majors: {font: 'Majors', weight: '800 condensed', trim: '#7cc3f0', round: 0},
    };
    const up = s => String(s || '').toUpperCase();
    const mix = (hex, to, part) => '#' + [1, 3, 5].map(i => Math.round(parseInt(hex.slice(i, i + 2), 16) * (1 - part) + parseInt(to.slice(i, i + 2), 16) * part).toString(16).padStart(2, '0')).join('');
    const bright = c => parseInt(c.slice(1, 3), 16) * .3 + parseInt(c.slice(3, 5), 16) * .59 + parseInt(c.slice(5, 7), 16) * .11;
    const spare = (w, h) => Object.assign(document.createElement('canvas'), {width: Math.ceil(w), height: Math.ceil(h)});

    function tools(canvas, art) {
        const c = canvas.getContext('2d'), {width: W, height: H} = canvas, look = LOOKS[art.look] || LOOKS.barnstormers;
        const set = size => { c.font = `${look.weight || 400} ${size}px ${look.font}, 'Barlow Condensed', sans-serif`; };
        const shadow = (blur, y, dark, draw) => { c.save(); c.shadowColor = `rgba(0,0,0,${dark})`; c.shadowBlur = blur; c.shadowOffsetY = y; draw(); c.restore(); };
        /* y is the top of the capitals. Squeezed a little, then made smaller, if it is too wide. Returns how wide it came out */
        const text = (words, x, y, size, wide, colour, align = 'left') => {
            words = up(words);
            if (!words) return 0;
            set(size);
            const full = c.measureText(words).width, less = Math.min(1, wide / full), squeeze = Math.max(.86, less), k = Math.min(1, less / squeeze);
            c.fillStyle = colour; c.textBaseline = 'alphabetic'; c.textAlign = align;
            const tall = c.measureText('H').actualBoundingBoxAscent;
            c.save(); c.translate(x, y + tall / 2 + tall * k / 2); c.scale(squeeze * k, k); c.fillText(words, 0, 0); c.restore();
            return full * squeeze * k;
        };
        const tall = size => { set(size); return c.measureText('H').actualBoundingBoxAscent; };
        const place = (img, [x0, y0, x1, y1], down = .5, across = .5) => {
            const k = Math.min((x1 - x0) / img.width, (y1 - y0) / img.height), w = img.width * k, h = img.height * k;
            return [x0 + (x1 - x0 - w) * across, y0 + (y1 - y0 - h) * down, w, h];
        };
        const fit = (img, box, ...where) => { if (img) shadow(14, 4, .45, () => c.drawImage(img, ...place(img, box, ...where))); };
        const box = (x, y, w, h, fill, round = look.round) => { c.fillStyle = fill; c.beginPath(); c[c.roundRect ? 'roundRect' : 'rect'](x, y, w, h, round); c.fill(); };
        /* What is left of a line that leans like the player wipe's */
        const lean = H * .25, left = (x, wide = 0) => { c.beginPath(); if (wide) { c.moveTo(x, 0); c.lineTo(x + wide, 0); c.lineTo(x + wide - lean, H); c.lineTo(x - lean, H); } else { c.moveTo(-lean, 0); c.lineTo(x, 0); c.lineTo(x - lean, H); c.lineTo(-lean, H); } c.closePath(); };
        const texture = alpha => { if (!art.texture) return; const k = Math.max(W / art.texture.width, H / art.texture.height); c.save(); c.globalAlpha = alpha; c.drawImage(art.texture, 0, 0, art.texture.width * k, art.texture.height * k); c.restore(); };

        function ground(colour, trim, split, close) {
            const dark = c.createRadialGradient(W * .74, H * .4, 0, W * .74, H * .4, Math.max(W, H) * .7);
            dark.addColorStop(0, '#2f3036'); dark.addColorStop(1, '#0d0e10');
            c.fillStyle = dark; c.fillRect(0, 0, W, H); texture(.5);
            c.save(); left(split); c.clip();
            const paint = c.createLinearGradient(0, 0, W * .8, H);
            paint.addColorStop(0, mix(colour, '#ffffff', .13)); paint.addColorStop(.45, colour); paint.addColorStop(1, mix(colour, '#000000', .42));
            c.fillStyle = paint; c.fillRect(0, 0, W, H);
            if (close) {                                    // a big faded close-up, in the team's colour
                const size = Math.max(W, H) * 1.05;
                c.save(); c.globalAlpha = .3; c.globalCompositeOperation = 'luminosity'; c.drawImage(close, ...place(close, [-size * .32, H * .02, size * .68, H * .02 + size])); c.restore();
            }
            texture(.5);
            c.restore();
            c.fillStyle = trim; left(split, Math.max(8, W * .009)); c.fill();
            c.fillStyle = 'rgba(255,255,255,.3)';
            for (let x = W * .1; x < W; x += W * .2) for (let y = H * .12; y < H; y += H * .25) { c.fillRect(x - 8, y - 1, 16, 2); c.fillRect(x - 1, y - 8, 2, 16); }
        }
        /* The cut-out photo with a coloured copy just behind it */
        function player(who, where, across = 1) {
            const img = who.pictures[0];
            if (!img) return;
            const [x, y, w, h] = place(img, where, 1, across), copy = spare(w, h), k = copy.getContext('2d');
            k.drawImage(img, 0, 0, w, h); k.globalCompositeOperation = 'source-in'; k.fillStyle = who.trim; k.fillRect(0, 0, w, h);
            c.save(); c.globalAlpha = .85; c.drawImage(copy, x + W * .016, y); c.restore();
            shadow(34, 0, .5, () => c.drawImage(img, x, y, w, h));
        }
        const fade = (from, till, dark = .82) => { const g = c.createLinearGradient(0, from, 0, till); g.addColorStop(0, 'rgba(8,9,11,0)'); g.addColorStop(1, `rgba(8,9,11,${dark})`); c.fillStyle = g; c.fillRect(0, from, W, H - from); };
        const net = ([x0, y0, x1, y1]) => art.net ? fit(art.net, [x0, y0, x1, y1], .5, 0) : text(art.name, x0, y0 + 20, 50, x1 - x0, '#fff');
        const foot = (y, note = '', end = W > H ? 860 : W - 60, x = 60) => {
            c.fillStyle = 'rgba(255,255,255,.35)'; c.fillRect(x, y - 24, end - x, 2);
            const w = text(art.foot, x, y, 38, (end - x) * .62, '#fff');
            text(w ? note || art.date : [note, art.date].filter(Boolean).join('  |  '), w ? end : x, y, 34, (end - x) * (w ? .35 : 1), '#c9ccd2', w ? 'right' : 'left');
        };
        return {c, W, H, look, text, tall, fit, box, ground, player, fade, net, foot, shadow, place};
    }

    /* One team's part of the score: its logo, name and runs on its own colour */
    function bar(t, art, side, runs, [x, wide, y, h], won) {
        const colour = art.colours[side], {c, look} = t, paint = c.createLinearGradient(x, y, x + wide, y + h);
        paint.addColorStop(0, mix(colour, '#ffffff', .1)); paint.addColorStop(1, mix(colour, '#000000', .3));
        t.shadow(18, 6, .5, () => t.box(x, y, wide, h, paint));
        c.save(); c.beginPath(); c[c.roundRect ? 'roundRect' : 'rect'](x, y, wide, h, look.round); c.clip();
        if (art.logos[side]) { c.globalAlpha = .13; c.drawImage(art.logos[side], ...t.place(art.logos[side], [x + wide * .42, y - h * .9, x + wide * .42 + h * 2.8, y + h * 1.9])); c.globalAlpha = 1; }
        c.fillStyle = 'rgba(0,0,0,.34)'; c.fillRect(x + wide - h * 1.35, y, h * 1.35, h);
        if (won) { c.fillStyle = look.trim; c.fillRect(x + wide - h * 1.35 - 8, y, 8, h); }
        c.restore();
        t.fit(art.logos[side], [x + 18, y + 12, x + 18 + h * 1.05, y + h - 12]);
        const size = h * .6;
        t.shadow(8, 3, .4, () => {
            t.text(art.nicks[side], x + h * 1.05 + 44, y + (h - t.tall(size)) / 2, size, wide - h * 2.4 - 80, won ? '#fff' : '#dadce1');
            t.text(runs, x + wide - h * .675, y + (h - t.tall(h * .86)) / 2, h * .86, h * 1.15, won ? '#fff' : '#dadce1', 'center');
        });
    }

    function final(canvas, shape, art, g, over) {
        const t = tools(canvas, art), at = shape.final, who = art.who[0], colour = who ? who.colour : art.colours[art.ours], trim = who ? who.trim : t.look.trim;
        const runs = {away: +g.away_R, home: +g.home_R}, led = runs.away === runs.home ? '' : runs.away > runs.home ? 'away' : 'home', shown = who && who.pictures.length;
        t.ground(colour, trim, shape.split, shown ? who.pictures[1] || who.pictures[0] : null);
        const [x, wide, y, h] = at.bars, low = t.W > t.H ? t.H * .55 : y - 330;
        if (shown) t.player(who, at.photo, t.W > t.H ? .6 : 1);
        else { const logo = art.logos[led || art.ours], [x0, y0, x1, y1] = at.photo, gap = (x1 - x0) * .1; t.fit(logo, [x0 + gap * 1.6, y0 + gap * (t.W > t.H ? 1 : 3), Math.min(x1, t.W) - gap * .8, y1 - gap]); }
        t.fade(low, y + 60, t.W > t.H ? .6 : .85);
        t.net(shape.net);
        /* Before the last out it says the inning, so an unfinished score can't pass for a final one */
        const title = over ? up(art.title) === 'FINAL' ? g.tag : art.title : g.tag, [tx, ty, size] = at.title;
        t.shadow(24, 8, .5, () => t.text(title, tx, ty, size, t.W > t.H ? 780 : shown ? 425 : 800, '#fff'));
        if (shown) {
            const [wx, wy, align] = at.who;
            if (t.W > t.H) {                                // on a plate, since a jersey can be white
                const name = `${who.first} ${who.last}`, w = Math.max(...[[name, 60], [who.line, 38]].map(([words, big]) => { t.tall(big); return t.c.measureText(up(words)).width; }));
                t.box(wx - Math.min(w, t.W * .56) - 26, wy - 84, Math.min(w, t.W * .56) + 52, 146, 'rgba(13,14,16,.86)');
            }
            t.shadow(12, 3, .7, () => { t.text(`${who.first} ${who.last}`, wx, wy - 58, 60, t.W * .56, '#fff', align); t.text(who.line, wx, wy + 8, 38, t.W * .56, who.trim, align); });
        }
        ['away', 'home'].forEach((s, i) => bar(t, art, s, g[s + '_R'], [x, wide - x, y + i * (h + 10), h], s === led));
        const short = {'Winning Pitcher': 'Win', 'Losing Pitcher': 'Loss', Starter: 'Starter', 'In Line to Win': 'In line to win', 'In Line to Lose': 'In line to lose'};
        const arms = ['left', 'right'].filter(s => g[s + '_last']).map(s => [short[g[s + '_caption']] || '', g[s + '_last'], g[s + '_line0']]);
        if (g.save) arms.push(['Save', ...g.save.replace(/^Save: /, '').split(/, (?=[^,]*$)/)]);
        arms.forEach(([label, last, did], i) => {
            const part = (wide - x) / arms.length, px = x + i * part;
            t.text(label, px, at.arms, 28, part - 30, t.look.trim);
            const w = t.text(last, px, at.arms + 34, 40, (part - 30) * .58, '#fff');
            t.text(did, px + w + 14, at.arms + 34 + t.tall(40) - t.tall(28), 28, part - 44 - w, '#c9ccd2');
        });
        t.foot(at.foot);
    }

    function star(canvas, shape, art, g, over) {
        const t = tools(canvas, art), at = shape.star, [one, two] = art.who, {trim} = one, flat = t.W > t.H, [bx, bw, by, bh] = at.boxes;
        t.ground(one.colour, trim, shape.split, one.pictures[1] || one.pictures[0]);
        const [x0, y0, x1, y1] = at.photo;
        if (two) { const mid = flat ? 1200 : t.W / 2; t.player(two, flat ? [mid - 40, y0 + 120, t.W + 60, y1] : [mid - 60, y0 + 236, t.W + 90, y1 - 60], .5); t.player(one, flat ? [mid - 420, y0 + 120, mid + 60, y1] : [-60, y0 + 236, mid + 90, y1 - 60], .5); }
        else if (one.pictures.length) t.player(one, at.photo, flat ? .6 : 1);
        else t.fit(art.logos.home, [x0 + 90, y0 + 90, Math.min(x1, t.W) - 60, y1 - 200]);
        if (!flat) t.fade(at.name[1] - 170, by, .88);
        else if (two) t.fade(t.H * .5, t.H * .95, .7);
        t.net(shape.net);
        const title = two && up(art.title) === 'PLAYER OF THE GAME' ? 'Players of the Game' : art.title, [tx, ty, size] = at.title;
        /* One word above another where there is room */
        const words = up(title).split(' '), lines = flat || two ? [title] : words.length > 2 ? [words[0], words.slice(1, -1).join(' '), words.at(-1)] : words;
        t.shadow(18, 5, .5, () => lines.forEach((w, i) => t.text(w, tx, ty + i * size * .98, lines.length > 1 ? size : flat ? size : 96, lines.length > 1 ? 420 : flat ? 700 : 960, '#fff')));
        const [nx, ny, nw] = at.name;
        if (two) [one, two].forEach((p, i) => {
            const half = (flat ? 800 : 960) / 2, px = flat ? 60 : 60 + i * half, py = flat ? 204 + i * 206 : ny + 130, wide = flat ? 780 : half - 30;
            t.shadow(14, 4, .6, () => { t.text(p.first, px, py, 44, wide, p.trim); t.text(p.last, px, py + 46, flat ? 84 : 92, wide, '#fff'); });
            t.text(p.line, px, py + (flat ? 128 : 138), 34, wide, '#fff');
        });
        else {
            const big = flat ? 180 : 190;
            t.shadow(24, 7, .55, () => { 
                const after = nx + t.text(one.first, nx, ny, 74, nw * .7, trim) + 24;
                t.text([one.number && '#' + one.number, one.position].filter(Boolean).join('  '), after, ny + t.tall(74) - t.tall(46), 46, nx + nw - after, '#fff');
                t.text(one.last, nx, ny + t.tall(74) + 22, big, nw, '#fff');
            });
            const rows = one.rows, gap = 12, w = (bw - (rows.length - 1) * gap - bx) / rows.length;
            rows.forEach((r, i) => {
                const px = bx + i * (w + gap);
                t.shadow(14, 5, .45, () => t.box(px, by, w, bh, '#f5f3ee'));
                t.text(r.value, px + w / 2, by + 18, 74, w - 20, '#17171a', 'center');
                t.text({'H-AB': 'Hits - At-bats', K: one.position === 'P' ? 'Strikeouts' : 'K', IP: 'Innings', H: 'Hits', R: 'Runs', BB: 'Walks', HR: 'Home runs'}[r.label] || r.label, px + w / 2, by + bh - 34, 26, w - 20, bright(one.colour) < 130 ? one.colour : '#4a4a50', 'center');
            });
        }
        /* The score in one line, whoever won first */
        const order = +g.away_R > +g.home_R ? ['away', 'home'] : ['home', 'away'], y = at.score, size2 = 46;
        let x = bx;
        for (const s of order) {
            t.fit(art.logos[s], [x, y - 12, x + 74, y + 58]);
            x += 88; x += t.text(art.nicks[s], x, y + 6, size2, 250, '#fff') + 16;
            x += t.text(g[s + '_R'], x, y + 6, size2, 90, t.look.trim) + 40;
        }
        const end = flat ? 860 : bw;
        if (end - x > 70) t.text(g.tag, end, y + 12, 34, end - x, '#c9ccd2', 'right');
        t.foot(at.foot, art.note);
    }
    return {final, star};
})();

/* The lettering of the look that is on, before anything is drawn in it */
const postFonts = (() => {
    const FILES = {league: [['League', 'Saira-800.woff2', {weight: '800'}], ['League', 'Saira-ext-800.woff2', {weight: '800', unicodeRange: 'U+100-151,U+154-17E,U+18F,U+192,U+1A0-1A1,U+1AF-1B0,U+1CD-1DC'}]],
        majors: [['Majors', 'Archivo.woff2', {weight: '100 900', stretch: '62% 125%'}]]}, asked = {};
    return look => asked[look] ||= Promise.all([document.fonts.load('40px Post'), document.fonts.load("600 40px 'Barlow Condensed'"), ...(FILES[look] || []).map(async ([name, file, about]) => {
        const face = new FontFace(name, `url(/brand/art/${file})`, about);
        try { document.fonts.add(await face.load()); } catch { delete asked[look]; }            // tried again next time, and drawn in the spare lettering until then
    })]);
})();
