"""Graphics filled in by hand. Every design has a list of the fields on it; a manual graphic is what was typed in each.

Fields are kept flat, as {'title': 'Matchup', 'rows.0.value': '.318'}, and put back together when the graphic is drawn.
"""
import hashlib
import json
import re

from live_stats import split_name

TEXT, PICTURE, COLOUR, TICK = 'text', 'picture', 'colour', 'tick'
INNINGS = 15


def _group(title, *fields):
    """Fields are (key, label) for words, or (key, label, kind)."""
    return title, [(f[0], f[1], f[2] if len(f) > 2 else TEXT) for f in fields]


def _rows(count, title, *fields, at='rows'):
    return [_group(f'{title} {n + 1}', *((f'{at}.{n}.{f[0]}', *f[1:]) for f in fields)) for n in range(count)]


def _stats(count):
    return _rows(count, 'Stat', ('label', 'Stat'), ('value', 'Number'))


def _side(side, first, last, *more):
    return _group('Left team' if side == 'away' else 'Right team', (f'{side}_first', first), (f'{side}_last', last), *more,
                  (f'{side}_logo', 'Logo', PICTURE), (f'{side}_colour', 'Colour', COLOUR))


def _sides(first, last, record=False, photo=False):
    return [_side(s, first, last, *([(f'{s}_record', 'Record')] if record else []), *([(f'{s}_shot', 'Photo', PICTURE)] if photo else [])) for s in ('away', 'home')]


LOOK = _group('Team', ('logo', 'Logo', PICTURE), ('colour', 'Colour', COLOUR))
PLAYER = _group('Player', ('first_name', 'First name'), ('last_name', 'Last name'), ('number', 'Number'), ('position', 'Position'), ('headshot', 'Photo', PICTURE))
SLAB = [_group('Words', ('heading', 'Header'), ('tab', 'Small tab')), PLAYER, LOOK, *_rows(3, 'Line', ('label', 'Stat'), ('value', 'Number'), ('text', 'Or your own words'))]
PITCHER = [PLAYER, LOOK, *_stats(4)]


def _score(side, name, *more):
    return _group('Away team' if side == 'away' else 'Home team', (f'{side}_{name}', 'Team'), *((f'{side}_{k}', k) for k in ('R', 'H', 'E', 'LOB')), *more,
                  (f'{side}_logo', 'Logo', PICTURE), (f'{side}_colour', 'Colour', COLOUR))


def _record(spot, title):
    return [_group(f'{title} pitcher', (f'{spot}_caption', 'Caption'), (f'{spot}_first', 'First name'), (f'{spot}_last', 'Last name'), (f'{spot}_number', 'Number'), (f'{spot}_line0', 'Line 1'),
                   (f'{spot}_line1', 'Line 2'), (f'{spot}_shot', 'Photo', PICTURE), (f'{spot}_logo', 'Logo', PICTURE), (f'{spot}_colour', 'Colour', COLOUR)),
            _group(f'{title} hitters', *((f'{spot}_{k}{n}', f'{label} {n + 1}') for n in range(4) for k, label in (('bat', 'Hitter'), ('did', 'Line'))))]


FIELDS = {
    'slab': SLAB, 'text_slab': SLAB,
    'stats': [_group('Words', ('tab', 'Small tab')), PLAYER, LOOK, *_stats(4)],
    'atbats': [_group('Words', ('heading', 'Header'), ('tab', 'Small tab')), PLAYER, LOOK, *_rows(4, 'At-bat', ('label', 'Inning'), ('value', 'What happened'))],
    'info': [PLAYER, LOOK, _group('Words', ('line1', 'Line 1'), ('line2', 'Line 2'))],
    'record': [_group('Words', ('heading', 'Which record'), ('value', 'Number'), ('label', 'Stat')), PLAYER, LOOK],
    'replay': [_group('Words', ('word', 'Word'), ('colour', 'Colour', COLOUR))],
    'ticker': [_group('Words', ('title', 'Words in the box'), *((f'items.{n}', f'Message {n + 1}') for n in range(8)), ('colour', 'Colour', COLOUR))],
    'player': [_group('Words', ('title', 'Title'), ('tab', 'Under the title'), ('mark_note', 'Words beside the arrow')), PLAYER, LOOK,
               *_rows(4, 'Stat', ('label', 'Stat'), ('value', 'Number'), ('mark', 'Arrow', TICK))],
    'pitchers': [_group('Words', ('title', 'Title'), ('note', 'Small line at the bottom')), *_sides('First name', 'Last name', photo=True),
                 *_rows(6, 'Stat', ('label', 'Stat'), ('away', 'Left'), ('home', 'Right'))],
    'matchup': [_group('Words', ('network_logo', 'Network logo', PICTURE), ('title', 'Title, when there is no logo'), ('venue', 'Stadium'), ('city', 'City'), ('round', 'Playoff round, in place of the city'), ('date', 'Date')), *_sides('City', 'Team', record=True)],
    'series': [_group('Words', ('title', 'Title'), ('line1', 'Line 1'), ('line2', 'Line 2'), ('line3', 'Line 3'), ('line4', 'Line 4')), *_sides('City', 'Team', record=True)],
    'week': [_group('Words', ('title1', 'Title, first line'), ('title2', 'Title, second line')), *_sides('First name', 'Last name', photo=True)],
    'event': [_group('Words', ('headline', 'Headline'), ('date', 'Date'), ('details', 'Details'), ('link', 'Web address'), ('image', 'Photo', PICTURE), ('colour', 'Colour', COLOUR))],
    'crew': [_group('Left', ('name1', 'Name'), ('sub1', 'Under the name')), _group('Right', ('name2', 'Name'), ('sub2', 'Under the name'))],
    'due': [_group('Words', ('title', 'Title'), ('tab', 'Small tab')), LOOK,
            *(_group(f'Batter {n}', (f'p{n}_first', 'First name'), (f'p{n}_last', 'Last name'), (f'p{n}_number', 'Number'), (f'p{n}_position', 'Position'), (f'p{n}_line', 'Line'),
                     (f'p{n}_shot', 'Photo', PICTURE)) for n in (1, 2, 3))],
    'change': [_group('Words', ('title', 'Title'), ('tab', 'Small tab'), ('replaces', 'Bottom left'), ('stands', 'Bottom right')), *PITCHER],
    'warming': [_group('Words', ('title', 'Title'), ('tab', 'Small tab')), *PITCHER],
    'star': [_group('Words', ('title', 'Title'), ('tab', 'Small tab')), LOOK,
             _group('Player', ('a_first', 'First name'), ('a_last', 'Last name'), ('number', 'Number'), ('position', 'Position'), ('a_shot', 'Photo', PICTURE)), *_stats(5),
             _group('If there are two', ('a_line', "First player's line"), ('b_name', 'Second player'), ('b_line', "Second player's line"), ('b_shot', 'Photo', PICTURE))],
    'linescore': [_group('Words', ('title', 'Title')), _score('away', 'nick'), _score('home', 'nick'),
                  *(_group(f'Column {n + 1}', (f'innings.{n}', 'Inning'), (f'away_runs.{n}', 'Away'), (f'home_runs.{n}', 'Home')) for n in range(INNINGS))],
    'weather': [_group('Words', ('heading', 'Heading'), ('tab', 'Small tab'), ('temp', 'Temperature'), ('condition', 'Conditions'), ('icon', 'Icon', PICTURE), ('colour', 'Colour', COLOUR)),
                *_rows(3, 'Line', ('label', 'Label'), ('value', 'Value'), ('extra', 'Small words'), ('icon', 'Icon', PICTURE))],
    'umpires': [_group('Words', ('head1', 'Title, first line'), ('head2', 'Title, second line'), ('heading', 'Small heading'), ('colour', 'Colour', COLOUR)),
                *_rows(4, 'Umpire', ('pill', 'Base'), ('name', 'Name'))],
    'leaders': [_group('Words', ('head1', 'Title, first line'), ('head2', 'Title, second line'), ('heading', 'Small heading'), ('tab', 'Small tab')), LOOK,
                *_rows(5, 'Player', ('name', 'Name'), ('value', 'Number'), ('icon', 'Logo', PICTURE))],
    'topfive': [_group('Words', ('title', 'Title'), ('heading', 'Small heading'), ('note', 'Line at the bottom')), _group('Behind it', ('colour', 'Colour', COLOUR)),
                *_rows(5, 'Player', ('rank', 'Place'), ('first', 'First name'), ('last', 'Last name'), ('value', 'Number'), ('team', 'Team'), ('playing', 'Highlight', TICK), ('shot', 'Photo', PICTURE), ('icon', 'Logo', PICTURE),
                       ('colour', 'Team colour', COLOUR))],
    **{k: [_group('Words', ('head1', 'Title, first line'), ('head2', 'Title, second line'), ('heading', 'Small heading'), ('tab', 'Small tab')), LOOK,
           *_rows(5, 'Row', ('cat', 'Stat'), ('name', middle), ('num', 'Number'), ('best', 'Picked out', TICK))] for k, middle in (('average', 'Beside it, such as CBL .265'), ('teamleaders', 'Name'))},
    'schedule': [_group('Words', ('title', 'Title'), ('heading', 'Dates'), ('city', 'City'), ('nick', 'Team')), LOOK,
                 *_rows(7, 'Day', ('dow', 'Day'), ('day', 'Date'), ('name', 'Game, such as vs Cardinals'), ('time', 'Time or result'), ('info', 'Place'), ('tag', 'Theme night'),
                        ('home', 'Home game', TICK), ('icon', 'Logo', PICTURE))],
    'summary': [_group('Words', ('title', 'Title'), ('tag', 'Final or inning'), ('heading', 'Small heading'), ('note', 'Line under the score'), ('save', 'Save')),
                _score('away', 'name', ('away_won', 'Won', TICK)), _score('home', 'name', ('home_won', 'Won', TICK)), *_record('left', 'Left'), *_record('right', 'Right')],
    'defense': [_group('Words', ('title1', 'First title'), ('title2', 'Second title'), ('title3', 'Third title')), LOOK,
                *(_group(f'{page}: {spot.upper()}', (f'f{spot}_first', 'First name'), (f'f{spot}_last', 'Last name'), (f'f{spot}_number', 'Number'), (f'f{spot}_position', 'Position'), (f'f{spot}_shot', 'Photo', PICTURE))
                  for page, spots in (('1st', ('lf', 'cf', 'rf')), ('2nd', ('3b', 'ss', '2b', '1b')), ('3rd', ('c', 'p', 'dh'))) for spot in spots)],
    'soon': [_group('Words', ('title', 'Title'), ('network_logo', 'Network logo', PICTURE), ('caption', 'Above the clock'), ('time', 'Count down to, such as 7:05 PM'), ('big', 'Or your own words'), ('note', 'Under the clock'), ('place', 'Last line')),
             *_sides('City', 'Team', record=True), _group('Behind it', ('cover', 'Cover the camera', TICK), ('colour', 'Colour', COLOUR))],
    'guest': [_group('Words', ('line1', 'Line 1'), ('line2', 'Line 2')), _group('Guest', ('first_name', 'First name'), ('last_name', 'Last name')), LOOK],
    'name': [_group('Words', ('name1', 'Name'), ('sub1', 'Under the name'))],
    'count_corner': [_group('Words', ('caption', 'Words beside the clock'), ('time', 'Count down to, such as 7:05 PM'), ('big', 'Or your own words'), ('colour', 'Colour', COLOUR))],
    'count_bar': [_group('Words', ('caption', 'Words beside the clock'), ('time', 'Count down to, such as 7:05 PM'), ('big', 'Or your own words'), ('line', 'Middle'), ('presented', 'Beside the sponsor'), ('colour', 'Colour', COLOUR))],
    'versus': [_group('Words', ('title', 'Title'), ('heading', 'Small heading')), *_sides('City', 'Team'), _group('Behind it', ('colour', 'Colour', COLOUR)),
               *_rows(7, 'Stat', ('label', 'Stat'), ('away', 'Left'), ('home', 'Right'), ('avg', 'CBL average'), ('away_best', 'Left leads', TICK), ('home_best', 'Right leads', TICK))],
    'keys': [_group('Words', ('title', 'Title')), *(_side(s, 'City', 'Team', *((f'{s}{n}', f'Key {n}') for n in (1, 2, 3))) for s in ('away', 'home')), _group('Behind it', ('colour', 'Colour', COLOUR))],
    'scoring': [_group('Words', ('title', 'Title'), ('heading', 'Small heading')), _group('Behind it', ('colour', 'Colour', COLOUR)),
                *_rows(16, 'Play', ('half', 'Inning, such as Bot 3'), ('name', 'Player'), ('how', 'What they did'), ('score', 'Score, such as CKB 3-1'), ('colour', 'Colour', COLOUR))],
    'around': [_group('Words', ('title', 'Title'), ('heading', 'Small heading')), _group('Behind it', ('colour', 'Colour', COLOUR)),
               *_rows(6, 'Game', ('away', 'Away team'), ('away_score', 'Away score'), ('home', 'Home team'), ('home_score', 'Home score'), ('status', 'Final, inning or time'),
                      ('away_won', 'Away won', TICK), ('home_won', 'Home won', TICK), ('away_logo', 'Away logo', PICTURE), ('home_logo', 'Home logo', PICTURE),
                      ('away_colour', 'Away colour', COLOUR), ('home_colour', 'Home colour', COLOUR))],
    'tape': [_group('Words', ('title', 'Title'), ('heading', 'Small heading')),
             *(_side(s, 'First name', 'Last name', (f'{s}_tag', 'Position and number'), (f'{s}_line', 'Under the name'), (f'{s}_shot', 'Photo', PICTURE)) for s in ('away', 'home')),
             _group('Behind it', ('colour', 'Colour', COLOUR)),
             *_rows(6, 'Line', ('label', 'Both sides'), ('away_label', 'Or left'), ('home_label', 'and right'), ('away', 'Left'), ('home', 'Right'))],
    'bracket': [_group('Words', ('title', 'Title'), *((f'head{n}', f'Round {n}') for n in (1, 2, 3, 4))), _group('Behind it', ('colour', 'Colour', COLOUR)),
                *_rows(7, 'Series', ('round', 'Round, 1 to 4'), ('away', 'Top team'), ('away_line', 'Place and record'), ('away_wins', 'Wins'), ('home', 'Bottom team'), ('home_line', 'Place and record'), ('home_wins', 'Wins'),
                       ('away_won', 'Top team won', TICK), ('home_won', 'Bottom team won', TICK), ('away_logo', 'Top logo', PICTURE), ('home_logo', 'Bottom logo', PICTURE),
                       ('away_colour', 'Top colour', COLOUR), ('home_colour', 'Bottom colour', COLOUR))],
    'brb': [_group('Words', ('title', 'Title'), ('network_logo', 'Network logo', PICTURE), ('tag', 'Inning'), ('line', 'Line at the bottom')),
            *(_group('Away team' if s == 'away' else 'Home team', (f'{s}_nick', 'Team'), (f'{s}_R', 'Runs'), (f'{s}_won', 'Won', TICK), (f'{s}_logo', 'Logo', PICTURE), (f'{s}_colour', 'Colour', COLOUR))
              for s in ('away', 'home')),
            _group('Due up', ('due_title', 'Heading'), ('due_logo', 'Logo', PICTURE), ('due_colour', 'Colour', COLOUR), ('bye', 'Words with no heading')),
            *(_group(f'Batter {n}', (f'p{n}_name', 'Name'), (f'p{n}_number', 'Number'), (f'p{n}_line', 'Line'), (f'p{n}_shot', 'Photo', PICTURE)) for n in (1, 2, 3)),
            _group('Behind it', ('colour', 'Colour', COLOUR))],
    'opener': [_group('Words', ('title', 'Title'), ('venue', 'Stadium'), ('date', 'Date'), ('between', 'Between the teams')),
               *(_side(s, 'City', 'Team', (f'{s}_record', 'Record')) for s in ('away', 'home')), _group('Behind it', ('colour', 'Colour', COLOUR))],
    'sting': [_group('Words', ('title', 'Title'), ('tag', 'Inning'), ('line', 'Line at the bottom'), ('network_logo', 'Network logo, when there is no score', PICTURE)),
              *(_group('Away team' if s == 'away' else 'Home team', (f'{s}_nick', 'Team'), (f'{s}_R', 'Runs'), (f'{s}_logo', 'Logo', PICTURE), (f'{s}_colour', 'Colour', COLOUR)) for s in ('away', 'home')),
              _group('Behind it', ('colour', 'Colour', COLOUR))],
    'signoff': [_group('Words', ('title', 'Title'), ('network_logo', 'Network logo', PICTURE), ('tag', 'Final or inning'), ('link', 'Web address'), ('handle', 'Social handle')),
                *(_group('Away team' if s == 'away' else 'Home team', (f'{s}_nick', 'Team'), (f'{s}_R', 'Runs'), (f'{s}_won', 'Won', TICK), (f'{s}_logo', 'Logo', PICTURE), (f'{s}_colour', 'Colour', COLOUR))
                  for s in ('away', 'home')),
                _group('Next home game', ('next_title', 'Heading'), ('next_name', 'Game, such as vs Red Sox'), ('next_date', 'Date'), ('next_time', 'Time'), ('next_info', 'Theme night'),
                       ('next_logo', 'Logo', PICTURE), ('bye', 'Words when there is no next game')),
                _group('Behind it', ('colour', 'Colour', COLOUR))],
    'tickets': [_group('Words', ('title', 'Title'), ('call', 'Under the code'), ('link', 'Web address, for the code too'), ('offer', 'Price or offer'), ('network_logo', 'Network logo', PICTURE)),
                _group('Next home game', ('next_title', 'Heading'), ('next_name', 'Game, such as vs Red Sox'), ('next_date', 'Date'), ('next_time', 'Time'), ('next_info', 'Theme night'),
                       ('next_logo', 'Logo', PICTURE), ('bye', 'Words when there is no next game')),
                _group('Behind it', ('colour', 'Colour', COLOUR))],
    'photo': [_group('Words', ('title', 'Title'), ('caption', 'Caption')), _group('Photo', ('image', 'Photo', PICTURE), ('crop', 'Fill the frame', TICK)), _group('Behind it', ('colour', 'Colour', COLOUR))],
    'coach': [_group('Words', ('line1', 'Line 1'), ('line2', 'Line 2')), _group('Coach', ('first_name', 'First name'), ('last_name', 'Last name')), LOOK],
    'bumper': [_group('Home team', ('colour', 'Colour', COLOUR), ('colour2', 'Edge colour', COLOUR))],
    'bar': [_group('Words', ('headline', 'Headline')), LOOK],
    'standings': [_group('Words', ('title', 'Title'), ('heading', 'Small heading')),
                  _group('Colours', ('colour', 'Background', COLOUR), ('away_colour', 'First highlight', COLOUR), ('home_colour', 'Second highlight', COLOUR)),
                  *_rows(12, 'Place', ('rank', 'Place'), ('name', 'Team'), ('record', 'W-L'), ('pct', 'PCT'), ('back', 'GB'), ('last10', 'Last 10'), ('streak', 'Streak'), ('cut', 'Playoff line under this team', TICK),
                         ('away', 'First highlight', TICK), ('home', 'Second highlight', TICK), ('icon', 'Logo', PICTURE))],
    'lineup': [_group('Words', ('title', 'Title'), ('head1', 'Side title, first line'), ('head2', 'Side title, second line')), LOOK,
               *_rows(9, 'Batter', ('number', 'Number'), ('name', 'Name'), ('position', 'Position')),
               *(_group(f'On the field: {title}', (f'f{spot}_number', 'Number'), (f'f{spot}_first', 'First name'), (f'f{spot}_last', 'Last name'), (f'f{spot}_shot', 'Photo', PICTURE))
                 for spot, title in (('p', 'P'), ('c', 'C'), ('1b', '1B'), ('2b', '2B'), ('3b', '3B'), ('ss', 'SS'), ('lf', 'LF'), ('cf', 'CF'), ('rf', 'RF'), ('dh', 'DH')))],
}
# Set on the page and never typed
FIXED = {'topfive': {'league': True}, 'umpires': {'league': True}, 'linescore': {'now': -1, 'batting': 'away'}, 'slab': {'type': 'player'}, 'text_slab': {'type': 'player'}}
# A row in these always keeps its place, even when it is blank
SET_ROWS = ('versus', 'lineup', 'pitchers', 'schedule', 'around', 'tape', 'bracket')
# Titles and labels, which a blank graphic still starts with. The rest is for the operator to type
LABELS = re.compile(r'(title\d?|head\d|label|pill|dow|innings\.\d+|\w+_caption|f\w+_position|\w*logo|\w*colour)$')


def kinds(design):
    return {key: kind for _, fields in FIELDS[design] for key, _, kind in fields}


def form(design):
    """The fields as the page needs them."""
    return [{'title': title, 'fields': [{'key': k, 'label': label, 'kind': kind} for k, label, kind in fields]} for title, fields in FIELDS[design]]


def clean(design, typed):
    """Only this design's fields, as short text."""
    typed, out = typed if isinstance(typed, dict) else {}, {}
    for key, kind in kinds(design).items():
        value = typed.get(key)
        if kind == TICK:
            out[key] = value is True
            continue
        text = str(value if value is not None else '')[:500 if kind == PICTURE else 120]
        if kind == PICTURE and not text.startswith(('/api/graphics/picture?path=', '/wordmarks/', '/jerseys/', '/brand/logo', '/no-photo.svg', 'https://', 'http://')) or kind == COLOUR and not re.fullmatch(r'#[0-9a-fA-F]{6}', text):
            text = ''
        out[key] = text
    return out


def take(design, graphic, blank=False):
    """The fields of a graphic as it is now. blank keeps only the titles and labels."""
    out = {}
    for key in kinds(design):
        value = graphic
        for part in key.split('.'):
            value = value.get(part) if isinstance(value, dict) else value[int(part)] if isinstance(value, list) and int(part) < len(value) else None
        out[key] = value if not blank or LABELS.search(key) else None
    if design == 'star' and graphic.get('two') and not blank:
        first, last = split_name(str(graphic.get('a_name') or ''))
        out.update(a_first=first, a_last=last)
    return clean(design, out)


def build(design, typed):
    """The graphic to draw, or None when nothing has been typed."""
    typed, of = clean(design, typed), kinds(design)
    words = set(of.values()) != {COLOUR}         # the sponsor bumper has only colours
    if not any(v for k, v in typed.items() if (of[k] == TEXT or not words) and not LABELS.search(k)):
        return None
    out = dict(FIXED.get(design, {}))
    lists = {}
    for key, value in typed.items():
        at, _, rest = key.partition('.')
        if not rest:
            out[at] = value
            continue
        n, _, name = rest.partition('.')
        row = lists.setdefault(at, {})
        if name:
            row.setdefault(int(n), {})[name] = value
        else:
            row[int(n)] = value
    out.update({k: list(rows.values()) for k, rows in lists.items()})
    if design == 'linescore':
        used = max((n + 1 for n in range(INNINGS) if out['innings'][n]), default=1)
        out.update({k: out[k][:used] for k in ('innings', 'away_runs', 'home_runs')})
    elif 'rows' in out and design not in SET_ROWS:
        main = 'name' if design in ('umpires', 'leaders', 'standings', 'scoring', 'teamleaders') else 'num' if design == 'average' else 'last' if design == 'topfive' else 'value'
        out['rows'] = [{'text': r['text']} if r.get('text') else {k: v for k, v in r.items() if k != 'text'} for r in out['rows'] if r[main] or r.get('text')]
    if design == 'schedule':
        for r in out['rows']:
            r.update(game=bool(r['name']), away=bool(r['name']) and not r['home'], home=bool(r['name']) and r['home'])
    if design == 'ticker':
        out['items'] = [t for t in out['items'] if t]
    if design == 'star':
        two = bool(out['b_name'])
        out.update(two=two, one=not two, a_name=f"{out['a_first']} {out['a_last']}".strip())
    if design == 'versus':
        out['rows'] = [r for r in out['rows'] if r['label'] and (r['away'] or r['home'])]
    if design in ('around', 'tape', 'bracket'):
        out['rows'] = [r for r in out['rows'] if r['away'] or r['home']]
    if design in ('leaders', 'bar', 'guest'):
        out['league'] = not out['logo']
    # Different words are a different graphic, so one manual graphic after another animates in like any other
    out['key'] = ['manual', hashlib.sha1(json.dumps(typed, sort_keys=True).encode()).hexdigest()[:12]]
    return out
