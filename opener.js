/* The show open and the break bumpers. All three looks' on-air pages use this, over their own background video, with cards made the way
   each look makes its own: card(colour) gives [classes, style]. Everything moves with CSS while .on is there, and a still picture, such as
   the one in the editor, shows how it ends up. The times add up to GOES_OFF in baseball_scoreboard.py. */
document.head.append(Object.assign(document.createElement('style'), {textContent: `
    .scene, .scene div, .scene img { position:absolute; box-sizing:border-box; } .scene { inset:0; opacity:0; transition:opacity .25s; } .on .scene { opacity:1; transition:none; }
    .scene img { object-fit:contain; filter:drop-shadow(0 6px 9px rgba(0,0,0,.45)); } .scene .w { white-space:nowrap; line-height:1.12; text-shadow:0 3px 6px rgba(0,0,0,.4); } .scene .c { text-align:center; }
    .scene .free { color:#fff; text-shadow:0 4px 12px rgba(0,0,0,.75); }
    .op-turn { inset:0; clip-path:inset(0 100% 0 0); }
    .on .op-turn { animation:op-through 2.6s linear var(--d) both; } .on .op-turn.back { animation-name:op-through-back; }
    .on .op-pop { animation:op-pop .7s cubic-bezier(.2,1.25,.4,1) var(--d) both; } .on .op-up { animation:op-up .6s cubic-bezier(.16,1,.3,1) var(--d) both; }
    .on .op-left { animation:op-left .75s cubic-bezier(.16,1,.3,1) var(--d) both; } .on .op-right { animation:op-right .75s cubic-bezier(.16,1,.3,1) var(--d) both; }
    @keyframes op-through { 0% { clip-path:inset(0 100% 0 0); animation-timing-function:cubic-bezier(.16,1,.3,1); } 30%, 84% { clip-path:inset(0); animation-timing-function:cubic-bezier(.7,0,.8,.4); } 100% { clip-path:inset(0 0 0 100%); } }
    @keyframes op-through-back { 0% { clip-path:inset(0 0 0 100%); animation-timing-function:cubic-bezier(.16,1,.3,1); } 30%, 84% { clip-path:inset(0); animation-timing-function:cubic-bezier(.7,0,.8,.4); } 100% { clip-path:inset(0 100% 0 0); } }
    @keyframes op-pop { from { opacity:0; transform:scale(.6); } } @keyframes op-up { from { opacity:0; transform:translateY(40px); } }
    @keyframes op-left { from { opacity:0; transform:translateX(-900px); } } @keyframes op-right { from { opacity:0; transform:translateX(900px); } }
    .settled *, .preview .scene *, .cut .scene * { animation:none !important; }
    .scene::before { content:''; position:absolute; inset:0; background:radial-gradient(ellipse at center, rgba(0,0,0,.5), rgba(0,0,0,.2)); }          /* so a card stands out over a background in its own colour */
    #air-opener { font-family:Impact,SlabSpare,sans-serif; text-transform:uppercase; }
    .op-steel { border:solid #3a3a3d; border-width:0 26px; border-radius:5px; box-shadow:inset 4px 0 #cf9b2f, inset -4px 0 #cf9b2f, 0 8px 18px rgba(0,0,0,.5); background-image:linear-gradient(rgba(255,255,255,.12), transparent 45%, rgba(0,0,0,.28)); }`}));

const opening = (() => {
    const safe = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
    const at = (x, y, w, h) => `left:${x}px;top:${y}px;width:${w}px;height:${h}px;`;
    const box = (cls, x, y, w, h, inside, css = '', after = 0) => `<div class="${cls}" style="${at(x, y, w, h)}--d:${after}ms;${css}">${inside}</div>`;
    const img = (src, x, y, w, h, after = 0) => src ? `<img src="${safe(src)}" class="op-pop" style="${at(x, y, w, h)}--d:${after}ms">` : '';
    /* Words are measured here, before they are drawn, and made smaller when they are too long. Every look's font for these is a narrow one */
    const pen = document.createElement('canvas').getContext('2d');
    function say(text, x, y, w, size, cls = '', css = '', after = null) {
        if (!text) return '';
        const stage = getComputedStyle(document.querySelector('#air, #air-opener')), caps = stage.textTransform === 'uppercase';
        pen.font = `${stage.fontWeight} 100px ${stage.fontFamily}`;
        if ('fontStretch' in pen) pen.fontStretch = parseFloat(stage.fontStretch) < 70 ? 'extra-condensed' : 'normal';
        const wide = pen.measureText(caps ? String(text).toUpperCase() : text).width * size / 100, fits = Math.min(size, size * (w - 8) / wide);
        return `<div class="w ${cls} ${after === null ? '' : 'op-up'}" style="left:${x}px;top:${y + (size - fits) * .56}px;width:${w}px;font-size:${fits}px;${after === null ? '' : `--d:${after}ms;`}${css}">${safe(text)}</div>`;
    }
    const START = 100, TURN = 2300, TOGETHER = START + 2 * TURN + 150;
    function opener(g, card) {
        /* One team at a time, right across the screen: the visitors from the left, then the home team from the right */
        const turn = (s, i) => {
            const [cls, css] = card(g[s + '_colour']), d = START + i * TURN, x = i ? 60 : 620, w = 1000;
            return `<div class="op-turn ${i ? 'back' : ''}" style="--d:${d}ms">` + box(cls, 110, 300, 1700, 480, img(g[s + '_logo'], i ? 1130 : 90, 40, 460, 400, d + 250) +
                say(g[s + '_first'], x, 62, w, 88, '', 'opacity:.88;', d + 300) + say(g[s + '_last'], x, 160, w, 190, '', '', d + 380) + say(g[s + '_record'], x, 376, w, 58, '', 'opacity:.88;', d + 460), css) + '</div>';
        };
        const side = (s, i) => {
            const [cls, css] = card(g[s + '_colour']);
            return box(`${cls} ${i ? 'op-right' : 'op-left'}`, i ? 980 : 160, 300, 780, 440, img(g[s + '_logo'], 215, 30, 350, 270, TOGETHER + 450) + say(g[s + '_last'], 50, 318, 680, 92, 'c', '', TOGETHER + 550), css, TOGETHER);
        };
        return turn('away', 0) + turn('home', 1) + say(g.title, 160, 130, 1600, 118, 'free c', '', TOGETHER + 350) + side('away', 0) + side('home', 1) +
            (g.between ? box('op-pop', 902, 462, 116, 116, say(g.between, 0, 26, 116, 56, 'c', 'text-shadow:none;'), 'border-radius:50%;background:#f8f4ea;color:#1b1d24;box-shadow:0 6px 14px rgba(0,0,0,.5);', TOGETHER + 600) : '') +
            say(g.venue, 160, 790, 1600, 76, 'free c', '', TOGETHER + 750) + say(g.date, 160, 886, 1600, 50, 'free c', '', TOGETHER + 850);
    }
    function sting(g, card) {
        const side = (s, i) => {
            const [cls, css] = card(g[s + '_colour']);
            return box(`${cls} ${i ? 'op-right' : 'op-left'}`, i ? 980 : 300, 500, 640, 190, img(g[s + '_logo'], 44, 22, 150, 146, 450) + say(g[s + '_nick'], 216, 60, 260, 62) + say(g[s + '_R'], 480, 34, 116, 112, 'c'), css, 150);
        };
        const score = g.away_nick && g.home_nick;
        return say(g.title, 160, score ? 250 : 640, 1600, 168, 'free c', '', 0) + (score ? side('away', 0) + side('home', 1) : g.network_logo ? img(g.network_logo, 560, 220, 800, 380, 150) : '') +
            say(g.tag, 160, 724, 1600, 72, 'free c', '', 500) + say(g.line, 160, score ? 828 : 850, 1600, 52, 'free c', '', 650);
    }
    return (g, card) => `<div class="scene">${(g.design === 'sting' ? sting : opener)(g, card)}</div>`;
})();
/* For a page that keeps an element for it. A new score while it is up just changes, with nothing coming on again */
function openingIn(el, html) {
    const up = el.classList.contains('on');
    if (!up) el.classList.remove('settled');
    if (el.drawn === html) return;
    el.classList.toggle('settled', up);
    el.innerHTML = el.drawn = html;
}
