"""The control panel for Ross DashBoard: a CustomPanel file (.grid) with a button for every graphic, made fresh each time it is downloaded.

The panel presses the same plain web addresses a Stream Deck does, and asks /api/panel once a second what is on air. Its script runs in
DashBoard's own JavaScript (Rhino), so it keeps to the old kind: var and function, no arrows or template strings."""
import io
import json
import os
import re
import xml.etree.ElementTree as ET
from html import escape

# Where each graphic that comes with the scoreboard goes, by its id. The ones a team saved itself go with the during the game ones, and the rest under More.
PRE_SHOW = (('starting-soon', 'Starting soon'), ('matchup', 'Matchup'), ('player-interview', 'Player interview'), ('lineup-home', 'Home lineup'), ('lineup-away', 'Away lineup'), ('pitchers', 'Starting pitchers'),
            ('keys', 'Keys to success'), ('weather', 'Weather'), ('umpires', 'Umpires'), ('anthem', 'Anthem'))
FILL = (('standings', 'League standings'), ('team-comparison', 'Team comparison'), ('', 'Select a player'), ('coach-home', 'Home coach'), ('coach-away', 'Away coach'), ('full-line', 'Full line'))
# What is typed on the Pre-show tab: the box, what it is called, how wide it is, and {graphic: the words it fills in}
TYPED = (('player', 'Player or #', 1, {'player-interview': 'name1'}), ('interviewer', 'Interviewer', 1, {'player-interview': 'name2'}), ('singer', 'Anthem singer', 1, {'anthem': 'name'}),
         ('words', 'Words for the full line', 3, {'full-line': 'headline'}))
# The In game and More tabs, a row at a time. Nothing that fills the screen is on the first
IN_GAME = (('Batter', (('batter', 'Batter'), ('at-bats', 'At-bats so far'), ('batter-info', 'Batter info'), ('batter-average', 'Batter and CBL'))),
           ('Pitcher', (('pitcher', 'Pitcher'), ('warming-up', 'Warming up'), ('pitching-change', 'New pitcher'))),
           ('Game', (('due-up', 'Due up'), ('linescore', 'Linescore'), ('record', 'Record'), ('replay', 'Replay'), ('leaders-home', 'Home team leaders'), ('leaders-away', 'Away team leaders'))),
           ('CBL leaders', (('leaders-hr', 'Home runs'), ('leaders-rbi', 'RBI'), ('leaders-avg', 'Average'), ('leaders-sb', 'Stolen bases'), ('leaders-k', 'Strikeouts'), ('leaders-era', 'ERA'))))
AFTER = ('player-of-the-game', 'interview', 'game-summary', 'scoring-summary', 'schedule', 'event', 'tickets', 'sign-off')
MORE = (('Between innings', (('crew', 'Commentary'), ('defense-home', 'Home defence'), ('defense-away', 'Away defence'), ('sponsor-bumper', 'Sponsor bumper'), ('to-break', 'Going to break'), ('from-break', 'Back from break'))),
        ('Around the league', (('around', ''), ('around-last', ''), ('series', ''), ('tape', ''), ('bracket', ''), ('compared', ''))),
        ('Leaders', (('top-hr', 'Home runs'), ('top-avg', 'Average'), ('top-era', 'ERA'), ('top-k', 'Strikeouts'))),
        ('Delays', (('rain-delay', ''), ('ticker', ''), ('forecast', ''), ('be-right-back', ''))),
        ('Other', ()))
# The scoring row: what the iPad's own buttons press, so Undo works on either
SCORING = (('Ball', 'ball', ''), ('Strike', 'strike', ''), ('Foul', 'foul', ''), ('Out', 'in-play', '{"out": true}'), *(key for side in ('away', 'home') for key in (
    (f'{side.title()} run', 'team-score', json.dumps({'team': side, 'stat': 'R', 'delta': 1})), (f'{side.title()} error', 'team-score', json.dumps({'team': side, 'stat': 'E', 'delta': 1})),
    (f'{side.title()} HR', 'hit', json.dumps({'type': 'hr', 'team': side})))), ('Undo', 'undo', ''))
PICTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'panel_pictures')          # what each graphic looks like, with made-up names
SPOTS = 24                      # on the Yours tab
SIZES = {'touch': {'side': 260, 'foot': 110, 'text': 20, 'gap': 8, 'score': 80, 'plate': 68, 'now': 50, 'shot': '.9'}, 'mouse': {'side': 190, 'foot': 66, 'text': 14, 'gap': 4, 'score': 48, 'plate': 46, 'now': 34, 'shot': '.7'}}
# The same for every team, so a colour always means the same thing. Red is only ever for what is on air, and a team's own colour goes around the buttons.
LOWER, FULL, ON, READY = 'bg#2B343C;fg#FFFFFF', 'bg#2C4C6B;fg#FFFFFF', 'bg#E0162B;fg#FFFFFF', 'bg#1E7B34;fg#FFFFFF'
PLAY, LOCKED = 'bg#4A3F6B;fg#FFFFFF', 'bg#1B2127;fg#6F7A83'
BREAK, QUIET, CHOSEN = 'bg#A8570B;fg#FFFFFF', 'bg#1B2127;fg#C9D3DA', 'bg#E7ECEF;fg#111111'
RED, COLOUR, STEEL, BACK, EDGE = '#B3141F', '#98111A', '#4A5662', '#12171B', '#3D4852'          # the league's red along the top, and steel for the rest so nothing else looks on air
HEAD = 92                       # how tall the strip along the top is

SCRIPT = r'''
var PORT = '%(port)s', GIVEN = '%(given)s', REMEMBER = 'scoreboard-address.txt';
var showing = 'stats', sendTo = 1, locked = true, plates = {away: '', home: ''};
var yours = [], painted = {}, heard = 0, asked = 0, said = 0, pictured = '', starting = true;

var base = function () {
    var a = String(params.getValue('address', 0)).replace(/\s/g, '').replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
    if (a === '') { a = 'localhost'; }
    return 'http://' + (a.indexOf(':') < 0 ? a + ':' + PORT : a);
};
var read = function (reply) {
    if (reply === null || reply === undefined) { return null; }
    if (/^\[B@/.test(String(reply))) { reply = new java.lang.String(reply, 'UTF-8'); }
    try { return JSON.parse(String(reply)); } catch (e) { return typeof reply === 'object' && String(reply) === '[object Object]' ? reply : null; }
};
var words = function (id, text) { if (painted['w' + id] !== text) { painted['w' + id] = text; ogscript.rename(id, text); } };
var colour = function (id, style) { if (painted['c' + id] !== style) { painted['c' + id] = style; ogscript.setStyle(id, style); } };
var tell = function (text) { said = new Date().getTime(); words('message', text); };

var press = function (path) {
    tell('');
    ogscript.asyncHTTP(base() + path + (path.indexOf('?') < 0 ? '?' : '&') + 'panel=1', 'GET', 'text/plain', '', function (reply) {
        var d = read(reply);
        if (!d) { tell('The scoreboard did not answer'); } else if (d.error) { tell(d.error); }
        look();
    });
};
/* Scoring sends what the iPad sends, so the same rules and the same Undo apply */
var score = function (play, data, done) {
    if (locked) { tell('Scoring is locked. Press Unlock first'); return; }
    tell('');
    ogscript.asyncHTTP(base() + '/api/' + play + '?panel=1', 'POST', 'application/json', data === '' ? '{}' : data, function (reply) {
        var d = read(reply);
        if (!d) { tell('The scoreboard did not answer'); } else if (d.error) { tell(d.error); } else { if (d.note) { tell(d.note); } if (done) { done(); } }
        look();
    });
};
/* A new pitcher, from what is typed beside the button. The box empties once they are in */
var newPitcher = function () {
    var v = box('newpitcher');
    if (v === '' || v === 'null') { tell('Type a name or number beside the button first'); return; }
    score('add-player-entry', JSON.stringify({role: 'pitcher', who: v}), function () { params.setValue('newpitcher', 0, ''); });
};
/* Each team's own buttons are in its colour, and all of them are dark while they are locked. It always opens locked */
var keys = function () {
    var i, id, side;
    for (i = 0; i < KEYS.length; i++) {
        id = KEYS[i]; side = /^s-away/.test(id) ? 'away' : /^s-home/.test(id) ? 'home' : '';
        colour(id, locked ? '%(locked)s' : side ? plates[side] || '%(play)s' : id === 's-undo' ? '%(lower)s' : '%(play)s');
    }
    words('lock', locked ? 'Unlock' : 'Lock'); colour('lock', locked ? '%(lower)s' : '%(ready)s');
};
var lock = function () { locked = !locked; tell(''); keys(); };
/* The boxes on the Pre-show tab. An empty one leaves what the graphic already says */
var box = function (id) { return String(params.getValue(id, 0)).replace(/^\s+|\s+$/g, ''); };
var typed = function (path, boxes) {
    var k, v;
    for (k in boxes) { v = box(boxes[k]); if (v !== '' && v !== 'null') { path += '&' + k + '=' + encodeURIComponent(v); } }
    press(path);
};
var pickPlayer = function () {
    var v = box('player');
    if (v === '' || v === 'null') { tell('Type a name or number under Player first'); return; }
    press('/api/player/toggle/any/' + encodeURIComponent(v.replace(/[\/#?]/g, '')) + '?as=' + showing + '&screen=' + sendTo);
};
/* The Players tab: what to show and on which screen, then a player */
var player = function (side, spot) { press('/api/player/toggle/' + side + '/' + spot + '?as=' + showing + '&screen=' + sendTo); };
var choose = function () {
    var i, kinds = ['stats', 'today', 'full'];
    for (i = 0; i < kinds.length; i++) { colour('as-' + kinds[i], showing === kinds[i] ? '%(chosen)s' : '%(lower)s'); }
    for (i = 1; i <= 2; i++) { colour('to-' + i, sendTo === i ? '%(chosen)s' : '%(lower)s'); }
};
var pickKind = function (kind) { showing = kind; choose(); };
var pickScreen = function (n) { sendTo = n; choose(); };
var people = function (all) {
    var sides = ['away', 'home'], i, n, t, p, id, up = false;
    for (i = 0; i < 2; i++) {
        t = all ? all[sides[i]] : null;
        words('side-' + sides[i], t ? t.team : '');
        for (n = 0; n < 10; n++) {
            p = t ? t.players[n] : null; id = 'pl-' + sides[i] + '-' + (n === 9 ? 'P' : n + 1);
            words(id, !p || p.name === '' ? (n === 9 ? 'P' : String(n + 1)) : p.spot + '.  ' + (p.number === '' ? '' : '#' + p.number + '  ') + p.name + (p.position === '' || p.spot === 'P' ? '' : '  ' + p.position) + (p.up ? '  (batting)' : ''));
            colour(id, p && p.on === 'air' ? '%(on)s' : '%(lower)s');
            if (p && p.on === 'air') { up = true; }
        }
    }
    colour('pick-player', up ? '%(on)s' : '%(lower)s');
};
var shot = function (name) { return 'bg-u:' + base() + '/api/dashboard-art/graphic/' + name + '.jpg;bg-fill:fit;bg-align:center'; };
/* The Yours tab: graphics saved on the Graphics page, filled in as they are made, so the panel never has to be downloaded again for one */
var own = function (all, up) {
    var i, y;
    yours = all || [];
    for (i = 0; i < SPOTS; i++) {
        y = yours[i];
        words('y-' + i, y ? y.name : ''); colour('y-' + i, !y ? '%(quiet)s' : up[y.id] ? '%(on)s' : y.full ? '%(full)s' : '%(lower)s');
        if (heard) { colour('pic-y-' + i, shot(y ? y.picture : 'blank')); }
    }
    words('yours-note', yours.length > SPOTS ? (yours.length - SPOTS) + ' more are on the Graphics page' : yours.length ? 'Saved on the Graphics page' : 'Graphics you save on the Graphics page show up here');
};
var mine = function (i) { if (yours[i]) { press('/api/slab/toggle?preset=' + yours[i].id); } };
var picture = function () {
    var url = base() + '/api/dashboard-art/CBL.jpg';
    if (pictured !== url) { pictured = url; ogscript.setStyle('head', 'bg-u:' + url + ';bg-fill:crop;bg-align:west');
        ogscript.setStyle('_top', 'bg-u:' + base() + '/api/dashboard-art/back/CBL.jpg;bg-fill:crop;bg-align:center');
        for (var id in PICTURES) { ogscript.setStyle('pic-' + id, shot(PICTURES[id])); }
        for (var i = 0; i < PAGES.length; i++) { ogscript.setStyle(PAGES[i], 'bg-u:' + base() + '/api/dashboard-art/page/CBL.jpg;bg-fill:tile'); }
    }
};
var remember = function () {
    if (starting) { return; }
    try { ogscript.saveToFile(REMEMBER, GIVEN + ' ' + String(params.getValue('address', 0)).replace(/\s/g, ''), true); } catch (e) { ogscript.debug('The address was not saved: ' + e); }
};
/* Dark for something that hasn't been used yet, green while it answers and red once it stops */
var lights = function (all) {
    var i, l, names = ['vmix', 'ipad', 'cbl'];
    for (i = 0; i < 3; i++) {
        l = all && all[names[i]] ? all[names[i]] : ['', ''];
        words('light-' + names[i], l[1]); colour('light-' + names[i], l[0] === 'good' ? '%(ready)s' : l[0] === 'bad' ? '%(on)s' : '%(quiet)s');
    }
};
var paint = function (d) {
    var i, n, s, up = {};
    for (i = 0; i < d.presets.length; i++) { up[d.presets[i]] = true; }
    for (i = 0; i < PRESETS.length; i++) { colour('p-' + PRESETS[i], up[PRESETS[i]] ? '%(on)s' : FULL[PRESETS[i]] ? '%(full)s' : '%(lower)s'); }
    for (n = 1; n <= 2; n++) {
        s = d['screen_' + n];
        words('screen-' + n, 'Screen ' + n + ': ' + (s.on ? s.name : 'clear'));
        colour('screen-' + n, s.on ? '%(on)s' : '%(quiet)s');
    }
    people(d.players); lights(d.lights); own(d.yours, up);
    if (d.cue_picture) { colour('pic-cue', shot(d.cue_picture)); }
    words('now-batter', d.now_batter); words('now-pitcher', d.now_pitcher); words('now-bases', d.now_bases);
    words('s-pitching-change', d.fielding + ' pitching change');
    words('box-warming', '<html><center>Warming up<br>Name or #</center></html>'); words('box-newpitcher', '<html><center>New ' + d.fielding + ' pitcher<br>Name or #</center></html>');
    colour('bug', d.bug ? '%(on)s' : '%(lower)s');
    words('s-away-run', d.away + ' run'); words('s-home-run', d.home + ' run'); words('s-away-error', d.away + ' error'); words('s-home-error', d.home + ' error'); words('s-away-hr', d.away + ' HR'); words('s-home-hr', d.home + ' HR');
    words('away', d.away + '  ' + d.away_runs + '   E' + d.away_errors); words('home', d.home + '  ' + d.home_runs + '   E' + d.home_errors);
    colour('away', d.away_style || '%(quiet)s'); colour('home', d.home_style || '%(quiet)s');
    plates.away = d.away_style; plates.home = d.home_style; keys();
    words('inning', d.inning); words('count', d.inning === 'Final' ? '' : d.balls + '-' + d.strikes); words('outs', d.inning === 'Final' ? '' : d.outs + ' out');
    words('cue', d.cue === '' ? 'Nothing selected' : d.cue);
    words('break', d['break'] === '' ? 'No break' : 'Break ' + d['break']);
};
var look = function () {
    asked = new Date().getTime();
    var from = base();
    ogscript.asyncHTTP(from + '/api/panel?t=' + asked, 'GET', 'text/plain', '', function (reply) {
        var d = read(reply);
        if (from !== base()) { return; }
        if (!d || !d.presets) { tell('Could not read the scoreboard. Check the address at the top. It said: ' + String(reply).substring(0, 60)); return; }
        heard = new Date().getTime();
        words('status', 'Connected'); colour('status', '%(ready)s');
        picture();
        paint(d);
    });
};
var tick = function () {
    var now = new Date().getTime(), i;
    if (now - heard > 4000) {
        words('status', 'Not connected'); colour('status', '%(warn)s');
        for (i = 0; i < PRESETS.length; i++) { colour('p-' + PRESETS[i], FULL[PRESETS[i]] ? '%(full)s' : '%(lower)s'); }
        colour('bug', '%(lower)s'); words('inning', ''); words('count', ''); words('outs', ''); words('away', ''); words('home', '');
        colour('away', '%(quiet)s'); colour('home', '%(quiet)s');
        for (i = 1; i <= 2; i++) { words('screen-' + i, 'Screen ' + i); colour('screen-' + i, '%(quiet)s'); }
        words('cue', ''); words('break', ''); people(null); lights(null); own(null, {});
        words('now-batter', ''); words('now-pitcher', ''); words('now-bases', '');
    }
    if (said && now - said > 6000) { said = 0; words('message', ''); }
    look();
};
var moved = function () { heard = 0; remember(); tick(); };
var begin = function () {
    try {
        var file = ogscript.createFileInput(REMEMBER);
        if (file) {
            var last = String(file.readString(file.getSize()));
            file.close();
            last = last.split(' ');                     // a panel downloaded again with another address starts from that one
            if (last.length === 2 && last[0] === GIVEN && /^[\w.:\/-]+$/.test(last[1])) {
                params.setValue('address', 0, last[1]);
            }
        }
    } catch (e) { ogscript.debug('Nothing saved yet'); }
    starting = false;
    choose(); keys();
    ogscript.installTimer('scoreboard', true, 0, 1000, tick);
};
'''


def picture_of(preset):
    """The little picture of a graphic: its own if it has one, or else its design's."""
    return next((n for n in (preset['id'], preset['slab'].get('design') or 'slab') if re.fullmatch(r'[\w-]+', n) and os.path.isfile(os.path.join(PICTURES, f'{n}.jpg'))), 'blank')


def _plain(text):
    """Without the characters a file like this can't hold."""
    return re.sub('[^\t\\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]', '', str(text or ''))


def face(name):
    """A button's words. DashBoard only wraps them onto a second line if they are written as HTML."""
    name = _plain(name)
    return f'<html><center>{escape(name)}</center></html>' if len(name) > 12 else name


def _mix(colour, other, part):
    a, b = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (colour, other))
    return '#' + ''.join(f'{round(x + (y - x) * part):02X}' for x, y in zip(a, b))


def _light(colour):
    return sum(int(colour[i:i + 2], 16) * n for i, n in ((1, .299), (3, .587), (5, .114)))


def plate(colour):
    """The style of a team's plate in the score: its colour, and words that read on it."""
    return f"bg{colour};fg{'#111111' if _light(colour) > 165 else '#FFFFFF'}"


def art(colour, logo='', texture=''):
    """The strip along the top, as a JPEG: the league's colour with a worn texture, and its logo."""
    from PIL import Image
    wide = 1920
    strip = Image.new('RGBA', (wide, HEAD), _mix(colour, '#000000', .15))
    shade = Image.linear_gradient('L').rotate(90, expand=True).resize((wide, HEAD))
    strip.paste(Image.new('RGBA', strip.size, _mix(colour, '#000000', .55)), (0, 0), shade.point(lambda n: n * 8 // 10))
    if texture:
        with Image.open(texture) as im:
            worn = im.convert('RGBA').resize((wide, wide * im.height // im.width)).crop((0, 300, wide, 300 + HEAD))
        strip.alpha_composite(worn)
    if logo:
        with Image.open(logo) as im:
            mark = im.convert('RGBA')
        mark.thumbnail((92, HEAD - 14), Image.LANCZOS)
        strip.alpha_composite(mark, (10 + (92 - mark.width) // 2, (HEAD - mark.height) // 2))
    out = io.BytesIO()
    strip.convert('RGB').save(out, 'JPEG', quality=90)
    return out.getvalue()


def _weave(size, light):
    """Jersey mesh as a see-through picture: rows of small holes, each with a lit lower edge."""
    from PIL import Image, ImageDraw
    tile = Image.new('RGBA', (56, 64), (255, 255, 255, 0))          # drawn at four times the size
    draw = ImageDraw.Draw(tile)
    for x, y in ((14, 16), (42, 48)):
        draw.ellipse((x - 10, y - 6, x + 10, y + 20), fill=(255, 255, 255, light))
        draw.ellipse((x - 10, y - 13, x + 10, y + 13), fill=(0, 0, 0, light * 3))
    tile = tile.resize((14, 16), Image.LANCZOS)
    out = Image.new('RGBA', size)
    for x in range(0, size[0], 14):
        for y in range(0, size[1], 16):
            out.paste(tile, (x, y))
    return out


def _jpeg(picture):
    out = io.BytesIO()
    picture.convert('RGB').save(out, 'JPEG', quality=88)
    return out.getvalue()


def cloth(colour):
    """What the buttons sit on: the same steel, very dark, as jersey mesh. It is tiled, so its edges meet."""
    from PIL import Image
    picture = Image.new('RGBA', (448, 512), _mix(colour, '#14191F', .8))
    picture.alpha_composite(_weave(picture.size, 22))
    return _jpeg(picture)


def backdrop(colour, texture=''):
    """Behind the whole panel: brushed and worn steel, lighter at the top."""
    from PIL import Image
    size = (1920, 1080)
    picture = Image.new('RGBA', size, _mix(colour, '#0E1216', .62))
    fall = Image.linear_gradient('L').resize(size)
    picture.paste(Image.new('RGBA', size, _mix(colour, '#0B0E11', .93)), (0, 0), fall)
    grain = Image.effect_noise((size[0] // 24, size[1]), 26).resize(size, Image.BICUBIC)              # long level streaks, like brushed metal
    for shade, streaks in (('#FFFFFF', grain.point(lambda n: max(0, n - 128) // 2)), ('#000000', grain.point(lambda n: max(0, 128 - n) // 2))):
        picture.paste(Image.new('RGBA', size, shade), (0, 0), streaks)
    if texture:
        with Image.open(texture) as im:
            picture.alpha_composite(im.convert('RGBA').resize(size))
    return _jpeg(picture)


def panel(presets, address, port, size='touch', full=(), ready=()):
    """The file, as bytes. presets are [{id, name, slab}], in the order the buttons go, and full the designs that fill the screen.
    ready are the ids of the ones that come with the scoreboard."""
    fit, port = SIZES.get(size) or SIZES['touch'], int(port)
    side, foot, gap = fit['side'], fit['foot'], fit['gap']
    own = {p['id'] for p in presets} - set(ready)
    presets = [p for p in presets if p['id'] not in own]              # the Yours tab asks for those
    shots = {}
    usual = f"size:{fit['text']};font:bold;txt-align:center;"
    pages, keys, made_so_far = [], [], []
    root = ET.Element('abs', contexttype='opengear', id='_top', keepalive='true', style=f'bg{BACK};')
    meta = ET.SubElement(root, 'meta')
    api = ET.SubElement(meta, 'api', id='scoreboard-script', name='Scoreboard')
    given = ET.SubElement(meta, 'params')
    address = re.sub(r'[^\w.:-]', '', str(address or '')) or 'localhost'
    ET.SubElement(given, 'param', access='1', maxlength='0', name='Scoreboard PC address', oid='address', type='STRING', value=address, widget='text')
    for id, name in (*((id, name) for id, name, _, _ in TYPED), ('warming', 'Warming up'), ('newpitcher', 'New pitcher')):
        ET.SubElement(given, 'param', access='1', maxlength='0', name=name, oid=id, type='STRING', value='', widget='text')
    ET.SubElement(meta, 'ogscript', handles='onload', id='begin', name='Start', targetid='_top').text = 'begin();'
    ET.SubElement(meta, 'ogscript', handles='onchange', id='moved', name='New address', oid='address').text = 'moved();'

    def label(to, name, id='', style=QUIET, **where):
        return ET.SubElement(to, 'label', name=name, style=f'{usual}{style};', **({'id': id} if id else {}), **where)

    def title(to, name, **where):
        return label(to, name, '', f"size:{min(15, fit['text'] - 1)};bg{EDGE};fg#FFFFFF", **where)

    def button(to, name, path, id='', style=LOWER, does='', **where):
        made_so_far.append(name)
        id = id or f'b-{len(made_so_far)}'
        made = ET.SubElement(to, 'button', buttontype='push', name=face(name), id=id, style=f"{usual}look:round;bdr:thick;bdr{EDGE};{style};", **where)
        ET.SubElement(made, 'task', tasktype='ogscript').text = does or f"press('{path}');"

    cell = {'fill': 'both', 'weightx': '1.0', 'weighty': '1.0', 'insets': f'{gap},{gap},{gap},{gap}'}

    # Along the top: the league's strip, with its logo in the picture, then who is connected to what
    head = ET.SubElement(root, 'abs', id='head', left='0', top='0', right='0', height=str(HEAD), style=f'bg{COLOUR};')
    ET.SubElement(head, 'label', name='Canadian Baseball League', left='116', top='14', width='420', height='36', style='size:22;font:bold;txt-align:west;fg#FFFFFF;')
    ET.SubElement(head, 'label', name='Graphics control', left='116', top='50', width='420', height='26', style='size:14;txt-align:west;fg#FFFFFF;')
    for name, oid, right, wide in (('Scoreboard PC', 'address', '160', '220'),):
        ET.SubElement(head, 'label', name=name, right=right, top='8', width=wide, height='22', style='size:13;font:bold;txt-align:west;fg#FFFFFF;')
        ET.SubElement(head, 'param', oid=oid, expand='true', right=right, top='32', width=wide, height='46', style='size:16;')
    label(head, 'Not connected', 'status', f'size:14;{BREAK}', right='10', top='32', width='138', height='46')

    top = HEAD + 6
    row = ET.SubElement(ET.SubElement(root, 'table', left='4', top=str(top), right='4', height=str(fit['plate'])), 'tr')
    big = f"size:{fit['text'] + 6}"
    for id, name, wide in (('away', '', '1.2'), ('home', '', '1.2'), ('inning', '', '.8'), ('count', '', '.7'), ('outs', '', '.8'), ('screen-1', 'Screen 1', '1.8'), ('screen-2', 'Screen 2', '1.8'), ('break', '', '.9')):
        label(row, name, id, QUIET if id[0] in 'sb' else f'{big};{QUIET}', **{**cell, 'weightx': wide})
    top += fit['plate'] + 4
    # Who is up, and whether everything is still there
    row = ET.SubElement(ET.SubElement(root, 'table', left='4', top=str(top), right='4', height=str(fit['now'])), 'tr')
    small = f"size:{fit['text'] - 3}"
    for id, wide in (('now-batter', '2.3'), ('now-pitcher', '2.5'), ('now-bases', '2.9'), ('light-vmix', '.9'), ('light-ipad', '.9'), ('light-cbl', '.9')):
        label(row, '', id, f'{small};{QUIET}', **{**cell, 'weightx': wide, 'insets': f"{fit['text'] // 7},{gap},{fit['text'] // 7},{gap}"})
    top += fit['now'] + 4
    row = ET.SubElement(ET.SubElement(root, 'table', left='4', top=str(top), right='4', height=str(fit['score'])), 'tr')
    button(row, 'Unlock', '', 'lock', LOWER, 'lock();', **cell)
    for name, play, data in SCORING:
        if name in ('Ball', 'Away run', 'Home run', 'Undo'):
            ET.SubElement(row, 'blank', **{**cell, 'weightx': '.15'})
        keys.append('s-' + name.lower().replace(' ', '-'))
        button(row, name, '', keys[-1], LOCKED, f"score('{play}', '{data}');", **cell)
    top += fit['score'] + 4
    where = {'top': str(top), 'bottom': str(foot + 44)}

    def column(name, items, cue=False, **at):
        title(root, name, top=str(top + gap), width=str(side - 2 * gap), height='38', **{k: str(int(v) + gap) for k, v in at.items()})
        table = ET.SubElement(root, 'table', width=str(side), **{**where, 'top': str(top + 44)}, **at)
        if cue:
            label(ET.SubElement(table, 'tr'), '', 'pic-cue', **{**cell, 'weighty': '0.9'})
            label(ET.SubElement(table, 'tr'), '', 'cue', **{**cell, 'weighty': '0.6'})
        for words, path, id, style in items:
            button(ET.SubElement(table, 'tr'), words, path, id, style, **cell)

    column('Rundown', (('Take', '/api/rundown/take', '', READY), ('Next', '/api/rundown/next', '', LOWER), ('Last', '/api/rundown/last', '', LOWER)), cue=True, left='4')
    column('Scorebug', (('Show or hide', '/api/scorebug/toggle', 'bug', LOWER), ('Due up in bug', '/api/scorebug/due', '', LOWER), ('Hits, errors, LOB', '/api/scorebug/line', '', LOWER),
                        ('Other scores', '/api/scorebug/scores', '', LOWER), ('Playoff series', '/api/scorebug/series', '', LOWER)), right='4')

    tabs = ET.SubElement(root, 'tab', id='graphics', left=str(side + 10), right=str(side + 10), tabposition='north', tabheight='44', style='size:18;font:bold;', **where)
    byid = {p['id']: p for p in presets}

    def sheet(name, id):
        pages.append(f'page-{id}')
        return ET.SubElement(tabs, 'abs', name=name, id=pages[-1])

    def graphic(to, p, name='', words=None, **where):
        shots[p['id']] = picture_of(p)
        path = f"/api/slab/toggle?preset={p['id']}"
        does = f"typed('{path}', {json.dumps(words)});" if words else ''
        button(to, name or p['name'], path, f"p-{p['id']}", FULL if p['slab'].get('design') in full else LOWER, does, **where)

    def pictured(table, ids, heading=''):
        """A row of little pictures, and the row for the buttons under them, with what the two are at the left."""
        above, under = ET.SubElement(table, 'tr'), ET.SubElement(table, 'tr')
        if heading:
            title(above, face(heading) if ' ' in heading else heading, **{**cell, 'weightx': '.75', 'rowspan': '2'})
        for id in [*ids, *[''] * (across - len(ids))]:
            if id.startswith('box-'):                           # says what goes in the box under it
                label(above, '', id, f"size:{min(15, fit['text'] - 4)};bg{EDGE};fg#FFFFFF", **{**cell, 'weighty': fit['shot'], 'insets': f'0,{gap},0,{gap}'})
                continue
            seen = id and (id in byid or id == 'player' or id.startswith('y-'))
            if id == 'player':
                shots[id] = 'player'
            ET.SubElement(above, 'label' if seen else 'blank', **({'name': '', 'id': f'pic-{id}', 'style': f'{usual}bg#1B2127;'} if seen else {}), **{**cell, 'weighty': fit['shot'], 'insets': f'{gap},{gap},0,{gap}'})
        return under

    # Pre-show: what is used every game, then what fills time, then the boxes to type in
    across = 6
    table = ET.SubElement(sheet('Pre-show', 'pre'), 'table', left='0', top='0', right='0', bottom='0')
    thin = {**cell, 'weighty': '0.4', 'colspan': str(across), 'insets': f'2,{gap},2,{gap}'}
    for heading, group in (('', PRE_SHOW), ('To fill time', FILL)):
        if heading:
            title(ET.SubElement(table, 'tr'), heading, **thin)
        for start in range(0, len(group), across):
            line = group[start:start + across]
            tr = pictured(table, [id or 'player' for id, _ in line])
            for id, name in line:
                if not id:
                    button(tr, name, '', 'pick-player', LOWER, 'pickPlayer();', **cell)
                elif id in byid:
                    graphic(tr, byid[id], name, {fills[id]: box for box, _, _, fills in TYPED if id in fills}, **cell)
                else:
                    ET.SubElement(tr, 'blank', **cell)              # it was deleted
            for _ in range(across - len(line)):
                ET.SubElement(tr, 'blank', **cell)
    names, boxes = ET.SubElement(table, 'tr'), ET.SubElement(table, 'tr')
    for id, name, wide, _ in TYPED:
        title(names, name, **{**thin, 'colspan': str(wide)})
        ET.SubElement(boxes, 'param', oid=id, expand='true', style='size:18;', **{**cell, 'weighty': '0.7', 'colspan': str(wide)})

    # A table whose rows each say what they are at the left
    def rows(name, id, groups):
        table = ET.SubElement(sheet(name, id), 'table', left='0', top='0', right='0', bottom='0')
        for heading, group in groups:
            if heading == 'Pitcher':                           # who is warming up never touches the game, and a pitching change is locked with the scoring
                arm, warm, new = (i for i, _ in group)
                tr = pictured(table, [arm, 'box-warming', warm, 'box-newpitcher', '', new], heading)
                for i, name in group:
                    if i != arm:
                        ET.SubElement(tr, 'param', oid='warming' if i == warm else 'newpitcher', expand='true', style='size:18;', **cell)
                    if i == new:
                        keys.append('s-pitching-change')
                        button(tr, 'Pitching change', '', keys[-1], LOCKED, 'newPitcher();', **cell)
                    if i in byid:
                        graphic(tr, byid[i], name, {'who': 'warming'} if i == warm else None, **cell)
                    else:
                        ET.SubElement(tr, 'blank', **cell)              # it was deleted
                continue
            for start in range(0, max(1, len(group)), across):
                tr = pictured(table, [i for i, _ in group[start:start + across]], heading)
                line = [(byid[i], name) if i in byid else None for i, name in group[start:start + across]]
                for found in line:
                    if found:
                        graphic(tr, *found, **cell)
                    else:
                        ET.SubElement(tr, 'blank', **cell)
                left = across - len(line)
                for _ in range(left):
                    ET.SubElement(tr, 'blank', **cell)

    rows('In game', 'game', IN_GAME)

    table = ET.SubElement(sheet('After the game', 'after'), 'table', left='0', top='0', right='0', bottom='0')
    for start in range(0, 4 * across, across):              # empty rows too, so a button is the same size on every tab
        mine = [i for i in AFTER[start:start + across] if i in byid]
        tr = pictured(table, mine)
        for i in mine:
            graphic(tr, byid[i], **cell)
        for _ in range(across - len(mine)):
            ET.SubElement(tr, 'blank', **cell)

    # Yours: empty places, filled in once the panel is connected
    page = sheet('Yours', 'yours')
    label(page, '', 'yours-note', 'size:14;txt-align:west;fg#C9D3DA', left='8', top='0', right='8', height='28')
    table = ET.SubElement(page, 'table', left='0', top='28', right='0', bottom='0')
    for start in range(0, SPOTS, across):
        tr = pictured(table, [f'y-{n}' for n in range(start, start + across)])
        for n in range(start, start + across):
            button(tr, '', '', f'y-{n}', QUIET, f'mine({n});', **cell)

    # More: everything else
    listed = set().union(AFTER, (id for id, _ in (*PRE_SHOW, *FILL)), (id for _, group in (*IN_GAME, *MORE) for id, _ in group))
    other = [(p['id'], p['name'].replace('First pitch countdown', 'Countdown')) for p in presets if p['id'] not in listed]
    rows('More', 'more', [(heading, group or other) for heading, group in MORE if group or other])

    page = sheet('Players', 'players')
    row = ET.SubElement(ET.SubElement(page, 'table', left='0', top='0', right='0', height='56'), 'tr')
    for name, id, does in (('Season stats', 'as-stats', "pickKind('stats');"), ('Today', 'as-today', "pickKind('today');"), ('Full screen', 'as-full', "pickKind('full');"), ('On screen 1', 'to-1', 'pickScreen(1);'), ('On screen 2', 'to-2', 'pickScreen(2);')):
        button(row, name, '', id, CHOSEN if id in ('as-stats', 'to-1') else LOWER, does, **cell)
    table = ET.SubElement(page, 'table', left='0', top='58', right='0', bottom='0')
    thin = {**cell, 'insets': f'2,{gap},2,{gap}'}
    row = ET.SubElement(table, 'tr')
    for side in ('away', 'home'):
        label(row, '', f'side-{side}', **thin)
    for spot in (*range(1, 10), 'P'):
        row = ET.SubElement(table, 'tr')
        for side in ('away', 'home'):
            button(row, str(spot), '', f'pl-{side}-{spot}', LOWER, f"player('{side}', '{spot}');", **thin)

    # Why the last button did nothing
    label(root, '', 'message', 'size:18;txt-align:west;fg#FFC93C', left='14', right='10', bottom=str(foot + 10), height='30')

    row = ET.SubElement(ET.SubElement(root, 'table', left='4', right='4', bottom='6', height=str(foot)), 'tr')
    button(row, 'Clear screen 1', '/api/slab/hide?screen=1', **cell)
    button(row, 'Clear screen 2', '/api/slab/hide?screen=2', **cell)
    button(row, 'Break roll-out', '/api/break-out', style=BREAK, **cell)
    button(row, 'Everything off now', '/api/roll-break', style=BREAK, **cell)

    values = {'port': port, 'given': address, 'on': ON, 'warn': BREAK, 'lower': LOWER, 'full': FULL, 'quiet': QUIET, 'ready': READY, 'play': PLAY, 'locked': LOCKED, 'chosen': CHOSEN}
    lists = {'PRESETS': [p['id'] for p in presets], 'FULL': {p['id']: True for p in presets if p['slab'].get('design') in full}, 'PAGES': pages, 'KEYS': keys, 'PICTURES': shots, 'SPOTS': SPOTS}
    api.text = ''.join(f'\nvar {k} = {json.dumps(v)};' for k, v in lists.items()) + re.sub(r'%\((\w+)\)s', lambda m: str(values[m[1]]), SCRIPT)
    ET.indent(root)
    return ET.tostring(root, encoding='UTF-8', xml_declaration=True)
