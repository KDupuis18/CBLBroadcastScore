/* The league's wipes, for full screen graphics to come on and go off with. All three looks' on-air pages use this.
   over(way) plays the wipe chosen for 'in' or 'out' and says true once it covers the screen: that is when to change what is under it.
   It says false if the wipe can't play, and the graphic then moves the way it usually does. */
function makeWipe(stage) {
    let chosen = null, stopped = () => {}, finished = Promise.resolve();
    const films = {};                       // wipe id -> its video, loaded before it is wanted
    const hide = v => { v.pause(); v.style.visibility = 'hidden'; v.currentTime = 0; };
    function set(choice) {
        chosen = choice;
        const used = ['in', 'out'].map(way => chosen && chosen[way]).filter(Boolean);
        for (const w of used) if (!films[w.id]) {
            const v = films[w.id] = document.createElement('video');
            Object.assign(v, {muted: true, playsInline: true, preload: 'auto', src: `/assets/wipe/${w.id}.webm`});
            v.style.cssText = 'position:absolute;inset:0;width:1920px;height:1080px;z-index:99;visibility:hidden;';
            v.onerror = () => { v.remove(); setTimeout(() => { if (films[w.id] === v) delete films[w.id]; }, 5000); };         // try again later
            stage.append(v);
        }
        for (const id of Object.keys(films)) if (!used.some(w => w.id === id) && films[id].paused) { films[id].remove(); delete films[id]; }
    }
    const can = (way, g) => !!(chosen && chosen[way] && g && chosen.designs.includes(g.design) && films[chosen[way].id] && films[chosen[way].id].readyState >= 3);
    function over(way) {
        const w = chosen[way], v = films[w.id];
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
    /* Change what is under the wipe with no movement of its own */
    function under(change) {
        stage.classList.add('cut');
        change();
        stage.getBoundingClientRect();
        stage.classList.remove('cut');
        for (const a of stage.getAnimations({subtree: true})) if (a.effect.getComputedTiming().endTime !== Infinity) a.finish();
    }
    return {set, can, over, under, done: () => finished, stop: () => stopped()};
}
