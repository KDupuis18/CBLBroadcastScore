/* The league's wipes, for full screen graphics to come on and go off with. All three looks' on-air pages use this.
   Each full screen says which it uses: g.wipes has 'in' and 'out', and g.wipe the photos when it comes on with a wipe of its player.
   over(way, g) plays that wipe and says true once it covers the screen: that is when to change what is under it.
   It says false if the wipe can't play, and the graphic then moves the way it usually does. */
function makeWipe(stage, font) {
    let stopped = () => {}, finished = Promise.resolve();
    const films = new Map();                // wipe id -> its video, loaded before it is wanted. The last ones used are kept
    const hide = v => { v.pause(); v.style.visibility = 'hidden'; v.currentTime = 0; };
    function load(id) {
        const v = films.get(id) || document.createElement('video');
        if (!v.src) {
            Object.assign(v, {muted: true, playsInline: true, preload: 'auto', src: `/assets/wipe/${id}.webm`});
            v.style.cssText = 'position:absolute;inset:0;width:1920px;height:1080px;z-index:99;visibility:hidden;';
            v.onerror = () => { v.remove(); setTimeout(() => { if (films.get(id) === v) films.delete(id); }, 5000); };         // try again later
            stage.append(v);
        }
        films.delete(id); films.set(id, v);
    }
    const film = (way, g) => g && g.wipes && g.wipes[way] ? films.get(g.wipes[way].id) : null;
    const loaded = v => !!v && v.readyState >= 3;
    const full = g => !!(g && g.wipes);
    const can = (way, g) => way === 'in' && !!photos(g).length || loaded(film(way, g));
    /* Whether what g comes on with has loaded. A graphic can go up the moment it is chosen, so it is waited for, but never for long */
    let asked = '', since = 0;
    function near(g) {
        if (key(g) !== asked) { asked = key(g); since = Date.now(); }
        const pics = g.wipe && skip !== key(g) ? g.wipe.photos : [];
        return Date.now() - since > 1500 || (pics.length ? pics.every(src => pictures[src] && pictures[src].here) : !(g.wipes && g.wipes.in) || loaded(film('in', g)));
    }
    function over(way, g) {
        if (way === 'in' && photos(g).length) return player(g);
        const w = g.wipes[way], v = film(way, g);
        let ended;
        finished = new Promise(done => ended = done);
        return new Promise(done => {
            let said = false, late;
            const say = covered => { if (!said) { said = true; clearTimeout(late); done(covered); } };
            const end = () => { say(false); hide(v); v.onended = null; stopped = () => {}; ended(); };
            const frame = (now, shown) => { if (shown.mediaTime * 1000 >= w.cut - 1) say(true); else if (!said) v.requestVideoFrameCallback(frame); };
            stopped = v.onended = end;
            late = setTimeout(end, w.cut + 1500);                       // stuck: give up on it
            setTimeout(() => { if (stopped === end) end(); }, w.length + 3000);
            v.style.visibility = 'visible';
            v.requestVideoFrameCallback(frame);
            v.play().catch(end);
        });
    }
    /* A player's own wipe, made from their photos, name, number and colours. The first photo is the one in front. */
    const pictures = {};                    // address -> the photo, once it has loaded
    function meet(g) {
        for (const w of g && g.wipes ? [g.wipes.out, g.wipes.in] : []) if (w) load(w.id);
        for (const [id, v] of films) if (films.size > 5 && v.paused) { v.remove(); films.delete(id); }
        for (const src of g && g.wipe ? g.wipe.photos : []) if (!pictures[src]) {
            const image = pictures[src] = new Image();
            image.onload = () => image.decode().then(() => image.here = true, () => image.here = true);
            image.onerror = () => setTimeout(() => delete pictures[src], 5000);
            image.src = src;
        }
    }
    /* A player who is already up doesn't wipe on again when only their numbers change */
    const key = g => g ? JSON.stringify([g.design, g.key]) : '', person = g => g && g.wipe ? [g.team, g.first_name, g.last_name].join('|') : '';
    let skip = '';
    function from(shown, next) {
        if (!next) skip = '';
        else if (shown && key(shown) !== key(next)) skip = person(next) && person(next) === person(shown) ? key(next) : '';
    }
    /* The one in front has to be here. The close-up can be the same one if the other isn't */
    const photos = g => { if (skip && skip === key(g)) return []; const here = (g && g.wipe ? g.wipe.photos : []).map(src => pictures[src] && pictures[src].here ? src : ''); return here[0] ? here.filter(Boolean) : []; };
    const FAST = 'cubic-bezier(.12,.9,.2,1)', SWEEP = 'cubic-bezier(.45,.05,.15,1)', LEAN = 270, LENGTH = 2900, COVERED = 1000, OPENS = 2350;
    const mix = (hex, to, much) => `color-mix(in srgb, ${hex} ${100 - much}%, ${to})`;
    function player(g) {
        const board = document.createElement('div'), [main, behind = main] = photos(g), trim = g.wipe.trim, colour = g.colour || '#8a0f16';
        board.dataset.wipe = '';
        board.style.cssText = `position:absolute;inset:0;width:1920px;height:1080px;overflow:hidden;z-index:99;color:#fff;white-space:nowrap;font:${font};text-transform:uppercase;`;
        const add = (to, css, words = '') => { const el = document.createElement('div'); el.style.cssText = 'position:absolute;' + css; el.textContent = words; to.append(el); return el; };
        const move = (el, frames, duration, delay = 0, easing = FAST, fill = 'both') => el.animate(frames, {duration, delay, easing, fill});
        const wide = (words, size) => { const el = add(board, `visibility:hidden;font-size:${size}px;`, words), w = el.offsetWidth; el.remove(); return w; };
        /* What is left of a slanted line at x along the top, and a blade that rides along such a line */
        const left = x => `polygon(-400px 0, ${x}px 0, ${x - LEAN}px 100%, -400px 100%)`, right = x => `polygon(${x}px 0, 2600px 0, 2600px 100%, ${x - LEAN}px 100%)`;
        const blade = (to, w, paint, from, till, duration, delay, easing, over = 20) => {
            const el = add(to, `left:-${LEAN}px;top:0;width:${LEAN + w}px;height:1080px;clip-path:polygon(${LEAN}px 0, 100% 0, ${w}px 100%, 0 100%);background:${paint};z-index:${over};`);
            move(el, [{transform: `translateX(${from}px)`}, {transform: `translateX(${till}px)`}], duration, delay, easing);
        };
        stage.append(board);

        /* Black crosses first, then the team's colour behind it. At the end a blade takes it all off, the same way */
        const all = add(board, 'inset:0;');
        all.animate([{clipPath: right(-60)}, {clipPath: right(1920 + LEAN + 60)}], {duration: 480, delay: OPENS, easing: 'cubic-bezier(.6,0,.75,.6)', fill: 'forwards'});
        blade(board, 60, trim, -60 - 60, 1920 + LEAN + 60, 480, OPENS, 'cubic-bezier(.6,0,.75,.6)');
        const black = add(all, 'inset:0;background:radial-gradient(60% 80% at 74% 40%, #2b2c31, #0d0e10);'), paint = add(all, `inset:0;background:linear-gradient(115deg, ${mix(colour, '#fff', 12)}, ${colour} 45%, ${mix(colour, '#000', 38)});`);
        const texture = to => add(to, 'inset:0;background:url(/wipe-texture.webp) 0 0/100% 100%;opacity:.5;');
        texture(black);
        move(black, [{clipPath: left(-60)}, {clipPath: left(1920 + LEAN + 60)}], 460, 0, SWEEP);
        blade(all, 26, '#fff', -60, 1920 + LEAN + 60, 460, 0, SWEEP);
        const SPLIT = 1390;
        move(paint, [{clipPath: left(-60)}, {clipPath: left(SPLIT)}], 560, 140, SWEEP);
        blade(all, 14, trim, -60, SPLIT, 560, 140, SWEEP, 1);

        /* The colour holds a big faded close-up. A second action photo is used here */
        const close = add(paint, `left:-300px;top:-60px;width:1500px;height:1500px;background:url("${behind}") 50% 0/contain no-repeat;filter:grayscale(1) contrast(1.15);mix-blend-mode:luminosity;opacity:.34;`);
        move(close, [{transform: 'translateX(-90px) scale(1.06)'}, {transform: 'translateX(30px) scale(1.06)'}], LENGTH, 0, 'linear');
        texture(paint);
        add(paint, 'inset:0;background:linear-gradient(90deg, rgba(0,0,0,.28), transparent 60%);');

        /* The player, uncovered as three blades pass. A headshot stops at the shoulders, so its near side is cut on the slant */
        const action = g.wipe.action, from = 470, who = add(all, 'inset:0;z-index:3;'), body = add(who, action ? 'left:800px;top:60px;width:1100px;height:1020px;' : 'left:850px;top:50px;width:1130px;height:1030px;');
        const shape = `-webkit-mask:url("${main}") 50% 100%/contain no-repeat;mask:url("${main}") 50% 100%/contain no-repeat;`;
        const shade = add(body, `inset:0;${shape}background:${trim};opacity:.85;`);
        add(body, `inset:0;background:url("${main}") 50% 100%/contain no-repeat;filter:drop-shadow(0 0 26px rgba(0,0,0,.45));`);
        move(who, [{clipPath: right(2300)}, {clipPath: right(action ? 300 : 1160)}], 520, from, SWEEP);
        move(body, [{transform: 'translateX(110px) scale(1.07)'}, {transform: 'translateX(0) scale(1.02)', offset: .32, easing: 'linear'}, {transform: 'translateX(-22px) scale(1.045)'}], LENGTH - from, from); body.style.transformOrigin = '50% 100%';
        move(shade, [{transform: 'translateX(150px)'}, {transform: 'translateX(26px)'}], 700, from + 60);
        [[96, 0], [34, 60], [12, 120]].forEach(([w, late]) => blade(all, w, '#fff', 2300, -400, 640, from + late, SWEEP));

        /* The name, a letter at a time in no order, in outline and then solid */
        const last = g.last_name || g.first_name || '', size = Math.min(230, 230 * 1010 / Math.max(1, wide(last, 230))), words = add(all, 'left:96px;top:0;width:1300px;height:1080px;z-index:6;');
        const write = (text, y, big, css, delay) => {
            const line = add(words, `left:0;top:${y}px;font-size:${big}px;line-height:${big * 1.1}px;white-space:pre;${css}`), letters = [...text];
            letters.forEach((c, i) => {
                const one = document.createElement('span'), at = delay + (i * 7 % Math.max(1, letters.length + (letters.length % 7 ? 0 : 1))) * 34;
                one.textContent = c; one.style.cssText = 'display:inline-block;white-space:pre;'; line.append(one);
                const drawn = {opacity: 1, color: 'transparent', webkitTextStrokeWidth: '2px', webkitTextStrokeColor: '#fff', textShadow: 'none'};
                one.animate([{...drawn, opacity: 0}, {...drawn, offset: .15}, {...drawn, offset: .7}, {opacity: 1, webkitTextStrokeWidth: '0px'}], {duration: 300, delay: at, fill: 'backwards'});
            });
        };
        const middle = 640;
        if (g.last_name) write(g.first_name || '', middle - size - 84, 84, `color:${trim};text-shadow:0 4px 14px rgba(0,0,0,.35);`, 640);
        write(last, middle - size, size, 'color:#fff;text-shadow:0 8px 26px rgba(0,0,0,.45);', 700);
        const about = [g.wipe.number && '#' + g.wipe.number, g.wipe.position].filter(Boolean).join('   ');
        if (about) { const tag = add(words, `left:2px;top:${middle + size * .1 + 26}px;padding:0 22px;font-size:46px;line-height:66px;background:#0d0e10;white-space:pre;`, about); move(tag, [{clipPath: 'inset(0 100% 0 0)'}, {clipPath: 'inset(0 0 0 0)'}], 360, 1000); }

        /* Small marks: a grid of crosses, a hatched strip and a line on the move, and the team's logo in the corner */
        for (let x = 0; x < 6; x++) for (let y = 0; y < 3; y++) { const cross = add(all, `left:${150 + x * 320}px;top:${170 + y * 330}px;width:18px;height:18px;opacity:.35;z-index:2;background:linear-gradient(#fff,#fff) 50% 50%/18px 2px no-repeat, linear-gradient(#fff,#fff) 50% 50%/2px 18px no-repeat;`); move(cross, [{opacity: 0}, {opacity: .35}], 120, 520 + (x * 5 + y * 3) % 7 * 50); }
        const hatch = add(all, 'left:98px;top:980px;width:210px;height:18px;z-index:6;background:repeating-linear-gradient(120deg, #fff 0 3px, transparent 3px 10px);opacity:.8;'); move(hatch, [{clipPath: 'inset(0 100% 0 0)'}, {clipPath: 'inset(0 0 0 0)', offset: .3}, {clipPath: 'inset(0 0 0 40%)'}], 1700, 760, 'ease-in-out');
        const line = add(all, `left:340px;top:988px;width:520px;height:3px;z-index:6;background:${trim};transform-origin:0 0;`); move(line, [{transform: 'scaleX(0)'}, {transform: 'none'}], 900, 860);
        if (g.logo) { const badge = add(all, `left:92px;top:64px;width:150px;height:150px;z-index:6;background:url("${g.logo}") 0 50%/contain no-repeat;filter:drop-shadow(0 4px 12px rgba(0,0,0,.4));`); move(badge, [{opacity: 0, transform: 'scale(1.6)'}, {opacity: 1, transform: 'none'}], 320, 980); }

        let ended;
        finished = new Promise(done => ended = done);
        return new Promise(done => {
            const end = () => { clearTimeout(cover); clearTimeout(gone); done(false); board.remove(); stopped = () => {}; ended(); };
            const cover = setTimeout(() => done(true), COVERED), gone = setTimeout(end, LENGTH);
            stopped = end;
        });
    }

    /* Change what is under the wipe with no movement of its own */
    function under(change) {
        stage.classList.add('cut');
        change();
        stage.getBoundingClientRect();
        stage.classList.remove('cut');
        for (const a of stage.getAnimations({subtree: true})) if (!a.effect.target?.closest('[data-wipe]') && a.effect.getComputedTiming().endTime !== Infinity) a.finish();
    }
    return {meet, from, near, can, full, over, under, done: () => finished, stop: () => { skip = ''; stopped(); }};
}
