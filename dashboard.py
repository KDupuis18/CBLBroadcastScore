"""The control panel for Ross DashBoard: a CustomPanel file (.grid) with a button for every graphic, made fresh each time it is downloaded.

The panel presses the same plain web addresses a Stream Deck does, and asks /api/panel once a second what is on air. Its script runs in
DashBoard's own JavaScript (Rhino), so it keeps to the old kind: var and function, no arrows or template strings."""
import re
import xml.etree.ElementTree as ET
from html import escape

WHEN = (('Before the game', ('soon', 'count_corner', 'count_bar', 'matchup', 'crew', 'umpires', 'name', 'lineup', 'pitchers')),
        ('During the game', ()),                # and anything not named here
        ('After the game', ('star', 'guest', 'summary', 'scoring', 'signoff')))
SIZES = {'touch': {'across': 4, 'down': 5, 'side': 260, 'foot': 120, 'text': 20, 'gap': 6}, 'mouse': {'across': 6, 'down': 10, 'side': 190, 'foot': 70, 'text': 14, 'gap': 2}}
DARK, ON, READY = 'bg#2A3238;fg#FFFFFF', 'bg#C8102E;fg#FFFFFF', 'bg#1E7B34;fg#FFFFFF'

SCRIPT = r'''
var PORT = '%(port)s', GIVEN = '%(given)s', REMEMBER = 'scoreboard-address.txt';
var painted = {}, heard = 0, asked = 0, said = 0;

var base = function () {
    var a = String(params.getValue('address', 0)).replace(/\s/g, '').replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
    if (a === '') { a = 'localhost'; }
    return 'http://' + (a.indexOf(':') < 0 ? a + ':' + PORT : a);
};
var read = function (reply) {
    if (reply === null || reply === undefined) { return null; }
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
var paint = function (d) {
    var i, n, s, up = {};
    for (i = 0; i < d.presets.length; i++) { up[d.presets[i]] = true; }
    for (i = 0; i < PRESETS.length; i++) { colour('p-' + PRESETS[i], up[PRESETS[i]] ? '%(on)s' : '%(dark)s'); }
    for (n = 1; n <= 2; n++) {
        s = d['screen_' + n];
        words('screen-' + n, 'Screen ' + n + ': ' + (s.on ? s.name : 'clear'));
        colour('screen-' + n, s.on ? '%(on)s' : '%(dark)s');
    }
    colour('bug', d.bug ? '%(on)s' : '%(dark)s');
    words('score', d.away + ' ' + d.away_runs + '   ' + d.home + ' ' + d.home_runs + '   ' + d.inning + (d.inning === 'Final' ? '' : '   ' + d.balls + '-' + d.strikes + ', ' + d.outs + ' out'));
    words('cue', d.cue === '' ? 'Nothing selected' : d.cue);
    words('break', d['break'] === '' ? '' : 'Break ' + d['break']);
};
var look = function () {
    asked = new Date().getTime();
    var from = base();
    ogscript.asyncHTTP(from + '/api/panel?t=' + asked, 'GET', 'text/plain', '', function (reply) {
        var d = read(reply);
        if (!d || !d.presets || from !== base()) { return; }
        heard = new Date().getTime();
        words('status', 'Connected'); colour('status', '%(ready)s');
        paint(d);
    });
};
var tick = function () {
    var now = new Date().getTime(), i;
    if (now - heard > 4000) {
        words('status', 'Not connected'); colour('status', '%(on)s');
        for (i = 0; i < PRESETS.length; i++) { colour('p-' + PRESETS[i], '%(dark)s'); }
        colour('bug', '%(dark)s'); words('score', 'Check the address above and that the scoreboard is open');
        for (i = 1; i <= 2; i++) { words('screen-' + i, 'Screen ' + i); colour('screen-' + i, '%(dark)s'); }
        words('cue', ''); words('break', '');
    }
    if (said && now - said > 6000) { said = 0; words('message', ''); }
    look();
};
var moved = function () {
    heard = 0;
    try { ogscript.saveToFile(REMEMBER, GIVEN + ' ' + String(params.getValue('address', 0)).replace(/\s/g, ''), true); } catch (e) { ogscript.debug('The address was not saved: ' + e); }
    tick();
};
var begin = function () {
    try {
        var file = ogscript.createFileInput(REMEMBER);
        if (file) {
            var last = String(file.readString(file.getSize()));
            file.close();
            last = last.split(' ');                     // a panel downloaded again with another address starts from that one
            if (last.length === 2 && last[0] === GIVEN && /^[\w.:\/-]+$/.test(last[1])) { params.setValue('address', 0, last[1]); }
        }
    } catch (e) { ogscript.debug('No address saved yet'); }
    ogscript.installTimer('scoreboard', true, 0, 1000, tick);
};
'''


def _plain(text):
    """Without the characters a file like this can't hold."""
    return re.sub('[^\t\\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]', '', str(text or ''))


def _face(name):
    """A button's words. DashBoard only wraps them onto a second line if they are written as HTML."""
    name = _plain(name)
    return f'<html><center>{escape(name)}</center></html>' if len(name) > 12 else name


def panel(presets, address, port, size='touch'):
    """The file, as bytes. presets are [{id, name, slab}], in the order the buttons go."""
    fit, port = SIZES.get(size) or SIZES['touch'], int(port)
    side, foot, gap = fit['side'], fit['foot'], fit['gap']
    usual = f"size:{fit['text']};font:bold;txt-align:center;"
    root = ET.Element('abs', contexttype='opengear', id='_top', keepalive='true', style='bg#12171B;')
    meta = ET.SubElement(root, 'meta')
    ids = ', '.join(f"'{p['id']}'" for p in presets if re.fullmatch(r'[\w-]+', p['id']))
    api = ET.SubElement(meta, 'api', id='scoreboard-script', name='Scoreboard')
    address = re.sub(r'[^\w.:-]', '', str(address or '')) or 'localhost'
    values = {'port': port, 'given': address, 'on': ON, 'dark': DARK, 'ready': READY}
    api.text = f'\nvar PRESETS = [{ids}];' + re.sub(r'%\((\w+)\)s', lambda m: str(values[m[1]]), SCRIPT)
    ET.SubElement(ET.SubElement(meta, 'params'), 'param', access='1', maxlength='0', name='Scoreboard PC address', oid='address', type='STRING', value=address, widget='text')
    ET.SubElement(meta, 'ogscript', handles='onload', id='begin', name='Start', targetid='_top').text = 'begin();'
    ET.SubElement(meta, 'ogscript', handles='onchange', id='moved', name='New address', oid='address').text = 'moved();'

    def label(to, name, id='', style='', **where):
        return ET.SubElement(to, 'label', name=name, style=f'{usual}{DARK};{style}', **({'id': id} if id else {}), **where)

    def button(to, name, path, id='', style=DARK, **where):
        made = ET.SubElement(to, 'button', buttontype='push', name=_face(name), style=f'{usual}{style};', **({'id': id} if id else {}), **where)
        ET.SubElement(made, 'task', tasktype='ogscript').text = f"press('{path}');"
        return made

    cell = {'fill': 'both', 'weightx': '1.0', 'weighty': '1.0', 'insets': f'{gap},{gap},{gap},{gap}'}
    label(root, 'Scoreboard PC', left='10', top='10', width='160', height='44', style='size:16;')
    ET.SubElement(root, 'param', oid='address', expand='true', left='180', top='10', width='260', height='44', style='size:18;')
    label(root, 'Not connected', 'status', left='450', top='10', width='170', height='44', style='size:16;')
    label(root, '', 'message', left='630', top='10', right='10', height='44', style='size:16;bg#12171B;fg#FFC000;')

    row = ET.SubElement(ET.SubElement(root, 'table', left='4', top='58', right='4', height='70'), 'tr')
    for id, name, wide in (('score', 'Score', '3.0'), ('screen-1', 'Screen 1', '2.0'), ('screen-2', 'Screen 2', '2.0'), ('break', '', '1.0')):
        label(row, name, id, **{**cell, 'weightx': wide})

    def column(title, items, **where):
        table = ET.SubElement(root, 'table', top='134', bottom=str(foot + 16), width=str(side), **where)
        if title:
            label(ET.SubElement(table, 'tr'), title, style='size:16;', **{**cell, 'weighty': '0.4'})
            label(ET.SubElement(table, 'tr'), '', 'cue', **{**cell, 'weighty': '0.8'})
        for name, path, id, style in items:
            button(ET.SubElement(table, 'tr'), name, path, id, style, **cell)

    column('Next in the rundown', (('Take', '/api/rundown/take', '', READY), ('Next', '/api/rundown/next', '', DARK), ('Last', '/api/rundown/last', '', DARK)), left='4')
    column('', (('Scorebug', '/api/scorebug/toggle', 'bug', DARK), ('Due up', '/api/scorebug/due', '', DARK), ('Hits, errors, LOB', '/api/scorebug/line', '', DARK),
                ('Other scores', '/api/scorebug/scores', '', DARK), ('Playoff series', '/api/scorebug/series', '', DARK)), right='4')

    tabs = ET.SubElement(root, 'tab', id='graphics', left=str(side + 10), right=str(side + 10), top='134', bottom=str(foot + 16), tabposition='north', tabheight='44', style='size:18;')
    named = {d for _, designs in WHEN for d in designs}
    for title, designs in WHEN:
        mine = [p for p in presets if re.fullmatch(r'[\w-]+', p['id']) and (p['slab'].get('design') in designs or not designs and p['slab'].get('design') not in named)]
        full = fit['across'] * fit['down']              # more than this is another tab, so the buttons stay a good size
        for n in range(max(1, -(-len(mine) // full))):
            page = ET.SubElement(tabs, 'abs', name=f'{title} {n + 1}' if len(mine) > full else title, id=f'{title.split()[0].lower()}-{n + 1}', style='bg#12171B;')
            if not mine:
                label(page, 'No graphics here yet', left='10', top='10', right='10', height='60')
                continue
            table, here = ET.SubElement(page, 'table', left='0', top='0', right='0', bottom='0'), mine[n * full:(n + 1) * full]
            for start in range(0, len(here), fit['across']):
                tr, line = ET.SubElement(table, 'tr'), here[start:start + fit['across']]
                for p in line:
                    button(tr, p['name'], f"/api/slab/toggle?preset={p['id']}", f"p-{p['id']}", **cell)
                for _ in range(fit['across'] - len(line)):
                    ET.SubElement(tr, 'blank', **cell)

    row = ET.SubElement(ET.SubElement(root, 'table', left='4', right='4', bottom='6', height=str(foot)), 'tr')
    button(row, 'Clear screen 1', '/api/slab/hide?screen=1', **cell)
    button(row, 'Clear screen 2', '/api/slab/hide?screen=2', **cell)
    button(row, 'Roll break: everything off', '/api/roll-break', style=ON, **{**cell, 'weightx': '2.0'})
    ET.indent(root)
    return ET.tostring(root, encoding='UTF-8', xml_declaration=True)
