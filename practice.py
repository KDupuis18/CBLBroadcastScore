"""Practice games: made-up player lines, so a crew can rehearse with real rosters.

The scorer keeps the count, outs, runs and runners as on any night. This makes up what each
batter did to fit that, and hands it over as a box score, the way the CBL's arrives.
"""
import random
from datetime import datetime, timedelta
from functools import lru_cache

import league
import scoring
from live_stats import HIT_RESULTS, NON_AB_RESULTS

FEED = 'practice'               # takes the place of a CBL game id
FIELD = ('C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF')
BASES = ('first', 'second', 'third')
RELIEF_FROM = 7                 # the inning each side goes to the bullpen in the made-up innings


HALF_SECONDS = 60               # the other games go quickly, so a short rehearsal sees scores change and a game end
OTHERS = (15, 4, -5)            # half innings already played in each of the other games when practice starts. The last hasn't begun


@lru_cache(maxsize=64)
def other_game(seed):
    """A made-up game between two other teams: (inning, top, outs, away runs, home runs) after every batter."""
    dice, runs, steps, inning = random.Random(seed), [0, 0], [], 1
    while True:
        for side in (0, 1):
            if side and inning >= 9 and runs[1] > runs[0]:
                break
            outs, on = 0, 0
            steps.append([(inning, not side, 0, *runs)])
            while outs < 3:
                roll = dice.random()
                if roll < .68:
                    outs += 1
                elif roll < .71:
                    runs[side], on = runs[side] + on + 1, 0
                else:
                    on += 1
                    if on > 2:
                        runs[side], on = runs[side] + 1, 2
                steps[-1].append((inning, not side, outs, *runs))
                if side and inning >= 9 and runs[1] > runs[0]:
                    break                   # walked off
        if inning >= 9 and runs[0] != runs[1]:
            return steps
        inning += 1


def _pairs(teams, seed):
    teams = sorted(teams)
    random.Random(seed).shuffle(teams)
    return list(zip(teams[::2], teams[1::2]))


def _final(away, home, seed, start=''):
    inning, _, _, a, h = other_game(seed)[-1][-1]
    return {'away': away, 'home': home, 'away_score': a, 'home_score': h, 'status': league._final('', inning), 'start': start}


def other_games(teams, seed, began, now):
    """Games between the teams that aren't in the practice game, the way league.games() has them, as they stand now."""
    out = []
    for n, ((away, home), ahead) in enumerate(zip(_pairs(teams, seed), OTHERS)):
        first = datetime.fromtimestamp(began - ahead * HALF_SECONDS)
        start = first.strftime('%I:%M %p').lstrip('0')
        gone, steps = (now - began) / HALF_SECONDS + ahead, other_game(f'{seed}-{n}')
        if gone < 0:
            out.append({'away': away, 'home': home, 'away_score': '', 'home_score': '', 'status': start, 'start': start})
        elif gone >= len(steps):
            out.append(_final(away, home, f'{seed}-{n}', start))
        else:
            half = steps[int(gone)]
            inning, top, outs, a, h = half[int(gone % 1 * len(half))]
            out.append({'away': away, 'home': home, 'away_score': a, 'home_score': h, 'start': start,
                        'status': league._inning({'inning': inning, 'halfInning': 'top' if top else 'bottom', 'outs': outs})})
    return out


def last_results(teams, seed, day):
    """Made-up results from the day before, the way league.schedule() has them."""
    before = (datetime.strptime(day, '%Y-%m-%d') - timedelta(days=1)).date().isoformat()
    return [{**_final(away, home, f'{seed}-last-{n}'), 'day': before} for n, (away, home) in enumerate(_pairs(teams, f'{seed}-last'))]


def pick_lineup(batters):
    """A batting order from a team's hitters: whoever bats most at each position, then the best left over."""
    spots = lambda p: str(p.get('position') or '').upper().replace(',', '/').split('/')
    pool = sorted((b for b in batters if 'P' not in spots(b)), key=lambda b: -(b.get('season_ab') or 0))
    chosen = []
    def take(spot, fits):
        player = next((b for b in pool if fits(spots(b))), None)
        if player:
            pool.remove(player)
            chosen.append((spot, player))
    for spot in FIELD:
        take(spot, lambda have: spot in have)
    # Nobody listed there: an outfielder or infielder, then anyone
    for spot in [s for s in FIELD if s not in [c[0] for c in chosen]]:
        kind = 'OF' if spot in ('LF', 'CF', 'RF') else 'IF'
        take(spot, lambda have: kind in have)
    for spot in [s for s in FIELD if s not in [c[0] for c in chosen]] + ['DH']:
        take(spot, lambda have: True)
    chosen.sort(key=lambda c: -(c[1].get('season_ab') or 0))
    return [{'name': b['fullName'], 'position': spot} for spot, b in chosen]


def side_batting(game):
    return 'away' if game['top_inning'] else 'home'


def everyone(team):
    return team['lineup'] + team.get('substituted_players', [])


def batted_in(game, side):
    return sum(p.get('rbi') or 0 for p in everyone(game[side])) + sum(w.get('rbi', 0) for w in game['practice']['waiting'] if w['side'] == side)


def mark(game, outs=0):
    """Remember how things stood when this batter came up."""
    game['practice']['turn'] = {'outs': outs, **{s: {'runs': game[s]['score']['R'], 'rbi': batted_in(game, s)} for s in ('away', 'home')}}


def guess(outs, homer, base, strikes, balls, in_play):
    """What the batter must have done, from what the scorer put in while they were up."""
    if outs >= 2:
        return 'GIDP'
    if outs == 1:
        return random.choices(('K', 'GO', 'FO'), (5, 2, 2) if strikes == 2 and not in_play else (0, 5, 4))[0]
    if base:
        return {'third': '3B', 'second': '2B'}.get(base) or ('BB' if balls == 3 and not in_play and random.random() < .6 else '1B')
    if homer:
        return 'HR'
    return random.choices(('1B', '2B', 'BB', 'HBP'), (62, 18, 0 if in_play else 17, 0 if in_play else 3))[0]


def finish_turn(game, base, needs_result, in_play=False, half_over=False):
    """A batter is done, and still the current one. Make up their line if no result button was used, and
    share out any runs nobody was credited with. base is where the batter is now."""
    side, before, waiting = side_batting(game), game['practice']['turn'], game['practice']['waiting']
    team, field = game[side], game['home' if side == 'away' else 'away']
    pitcher = field['pitchers'][field['current_pitcher_index']] if field['pitchers'] else {}
    batter = team['lineup'][team['current_batter_index']]
    total = team['score']['R']
    credited = sum(p.get('runs') or 0 for p in everyone(team)) + sum(1 for w in waiting if w['side'] == side and w.get('run'))
    charged = sum(p.get('runs_allowed') or 0 for p in field['pitchers']) + sum(w.get('charged', 0) for w in waiting if w['side'] == side)
    loose, crossed = max(0, total - credited), max(0, total - before[side]['runs'])
    if needs_result and batter.get('name'):
        # A half that is ended by hand ends on an out, even if it wasn't put in
        result = guess(max(int(half_over), game['outs'] - before['outs']), loose and crossed, base, game['strikes'], game['balls'], in_play)
        rbi = 0 if result in ('GIDP', 'K', 'BB', 'HBP') else min(4, max(0, crossed - max(0, batted_in(game, side) - before[side]['rbi'])))
        waiting.append({'side': side, 'name': batter['name'], 'pitcher': pitcher.get('name', ''), 'result': result, 'rbi': rbi})
        if result == 'HR':
            waiting.append({'side': side, 'name': batter['name'], 'run': True})
            loose -= 1
    # The rest came from whoever batted just before
    order, at = team['lineup'], team['current_batter_index']
    ahead = [p['name'] for p in (order[(at - n) % len(order)] for n in range(1, len(order))) if p.get('name')]
    for n in range(loose if ahead else 0):
        waiting.append({'side': side, 'name': ahead[n % len(ahead)], 'run': True})
    if total > charged and pitcher.get('name'):
        waiting.append({'side': side, 'pitcher': pitcher['name'], 'charged': total - charged})
    mark(game, 0 if half_over else game['outs'])


def substitute(game):
    """Make a change now and then for the scorer to bring in: one new pitcher for each side when it next takes the field, and one pinch hitter in a later inning."""
    here, now = game['practice'], [game['inning'], game['top_inning']]
    bench, began = here.get('bench') or {}, here.setdefault('began', now)
    if now == began or game.get('game_final') or game.get('batter_done') or game['balls'] or game['strikes']:
        return
    up = side_batting(game)
    field = 'home' if up == 'away' else 'away'
    arms, order = game[field]['pitchers'], game[up]
    if not game['outs'] and (bench.get(field) or {}).get('arm') and arms and arms[game[field]['current_pitcher_index']].get('pitch_count'):
        here.setdefault('changes', []).append({'side': field, 'spot': 'P', **bench[field].pop('arm')})
    elif game['outs'] and now[0] > began[0] and (bench.get(up) or {}).get('bat'):
        here.setdefault('changes', []).append({'side': up, 'spot': order['current_batter_index'], **bench[up].pop('bat')})


def who_is_in(game, side):
    """A side as the practice's CBL has it: the same as here, but for the changes it has made that aren't in here yet."""
    team, people = game[side], {}
    for p in everyone(team) + team['pitchers']:
        if p.get('name'):
            people[p['name']] = {'name': p['name'], 'number': str(p.get('number') or ''), 'played': True, 'pitched': any(p['name'] == a['name'] for a in team['pitchers'])}
    lineup = [{'name': p.get('name') or '', 'position': p.get('position') or ''} for p in team['lineup']]
    pitcher = team['pitchers'][team['current_pitcher_index']]['name'] if team['pitchers'] else ''
    for c in game['practice'].get('changes', []):
        if c['side'] != side or c['name'] in people:
            continue
        people[c['name']] = {'name': c['name'], 'number': c['number'], 'played': True, 'pitched': c['spot'] == 'P'}
        if c['spot'] == 'P':
            pitcher = c['name']
        else:
            lineup[c['spot']] = {'name': c['name'], 'position': lineup[c['spot']]['position']}
    return {'lineup': lineup, 'pitcher': pitcher, 'people': list(people.values())}


def box_score(game):
    """The box score the CBL would send now: today's numbers so far, plus what has been made up since the last one.
    Returns it with how many made-up entries it used."""
    waiting = list(game['practice']['waiting'])
    box = {}
    for side in ('away', 'home'):
        other = 'home' if side == 'away' else 'away'
        batters, pitchers = [], []
        for p in everyone(game[side]):
            if not p.get('name'):
                continue
            gs = p['game_stats']
            line = {'name': p['name'], 'number': str(p.get('number') or ''), 'pa': p.get('plate_appearances') or 0, 'ab': p.get('at_bats') or 0,
                    'h': p.get('hits') or 0, 'r': p.get('runs') or 0, 'rbi': p.get('rbi') or 0, 'sb': p.get('sb') or 0,
                    **{k.lower(): gs.get(k) or 0 for k in ('HR', '3B', '2B', 'K', 'BB', 'HBP', 'SAC')},
                    'how_out': {k: gs.get(k) or 0 for k in ('GO', 'FO', 'GIDP', 'ROE', 'FC')}}
            for w in waiting:
                if w['side'] != side or w.get('name') != p['name']:
                    continue
                if w.get('run'):
                    line['r'] += 1
                    continue
                r = w['result']
                line['pa'] += 1
                line['rbi'] += w['rbi']
                line['ab'] += r not in NON_AB_RESULTS
                line['h'] += r in HIT_RESULTS
                if r.lower() in line:
                    line[r.lower()] += 1
                elif r in line['how_out']:
                    line['how_out'][r] += 1
            batters.append(line)
        for p in game[side]['pitchers']:
            if not p.get('name'):
                continue
            line = {'name': p['name'], 'number': str(p.get('number') or ''), 'outs': p.get('outs_recorded') or 0, 'k': p.get('strikeouts') or 0,
                    'bb': p.get('walks') or 0, 'h': p.get('hits_allowed') or 0, 'r': p.get('runs_allowed') or 0}
            for w in waiting:
                if w['side'] == other and w.get('pitcher') == p['name']:
                    line['r'] += w.get('charged', 0)
                    line['k'] += w.get('result') == 'K'
                    line['bb'] += w.get('result') == 'BB'
                    line['h'] += w.get('result') in HIT_RESULTS
            pitchers.append(line)
        box[side] = {'batters': batters, 'pitchers': pitchers, 'now': who_is_in(game, side)}
    return box, len(waiting)


def rate(player, stat, usual, weight=60):
    """How often a batter does something, leaning on the usual rate until they have a season behind them."""
    return ((player.get(stat) or 0) + usual * weight) / ((player.get('season_ab') or 0) + weight)


def play_innings(game, until, new_pitcher, after_play):
    """Make up a whole game to the top of an inning. after_play keeps track of the lead, for the winning pitcher."""
    while game['inning'] < until:
        side = side_batting(game)
        team, field = game[side], game['home' if side == 'away' else 'away']
        if game['inning'] == RELIEF_FROM:
            new_pitcher('home' if side == 'away' else 'away')
        pitcher, start = field['pitchers'][field['current_pitcher_index']], team['score']['R']
        on, outs = [None, None, None], 0
        while outs < 3:
            batter = team['lineup'][team['current_batter_index']]
            roll, home = random.random(), []
            hit, power = rate(batter, 'season_h', .27), rate(batter, 'season_hr', .02)
            if on[0] and not on[1] and random.random() < min(.15, rate(on[0], 'season_sb', .04)):
                on[0]['sb'] += 1
                on[0]['game_stats']['SB'] = on[0]['game_stats'].get('SB', 0) + 1
                on[0], on[1] = None, on[0]
            if roll < .1:
                result = 'BB' if roll < .085 else 'HBP'
                if on[0]:
                    if on[1]:
                        if on[2]:
                            home.append(on[2])
                        on[2] = on[1]
                    on[1] = on[0]
                on[0] = batter
            elif random.random() < hit:
                kind = random.random()
                result = 'HR' if kind < min(.4, power / hit) else random.choices(('1B', '2B', '3B'), (76, 21, 3))[0]
                n = {'1B': 1, '2B': 2, '3B': 3, 'HR': 4}[result]
                for i in (2, 1, 0):
                    if on[i]:
                        to = i + n + (result != 'HR' and i > 0 and random.random() < .5)
                        runner, on[i] = on[i], None
                        if to > 2:
                            home.append(runner)
                        else:
                            on[to] = runner
                if n == 4:
                    home.append(batter)
                else:
                    on[n - 1] = batter
            else:
                result = random.choices(('K', 'GO', 'FO'), (3, 4, 3))[0]
                if result == 'GO' and on[0] and outs < 2 and random.random() < .3:
                    result, on[0] = 'GIDP', None
                    outs += 1
                    pitcher['outs_recorded'] += 1
                outs += 1
                pitcher['outs_recorded'] += 1
            is_hit, is_ab = result in HIT_RESULTS, result not in NON_AB_RESULTS
            batter['plate_appearances'] += 1
            batter['at_bats'] += is_ab
            batter['hits'] += is_hit
            batter['game_stats'][result] = batter['game_stats'].get(result, 0) + 1
            batter['at_bat_log'].append({'result': result, 'inning': game['inning'], 'half': 'top' if game['top_inning'] else 'bottom', 'is_hit': is_hit, 'is_ab': is_ab})
            batter['rbi'] += len(home)
            for runner in home:
                runner['runs'] += 1
            team['score']['R'] += len(home)
            team['score']['H'] += is_hit
            balls, strikes = (4 if result == 'BB' else random.randint(0, 3)), (random.randint(0, 2) if result == 'BB' else 3 if result == 'K' else random.randint(1, 3))
            for key, n in (('pitch_count', balls + strikes), ('balls', balls), ('strikes', strikes), ('runs_allowed', len(home)),
                           ('hits_allowed', is_hit), ('walks', result == 'BB'), ('strikeouts', result == 'K')):
                pitcher[key] += int(n)
            team['current_batter_index'] = (team['current_batter_index'] + 1) % len(team['lineup'])
            if home:
                scoring.add(game.setdefault('scoring', []), side_batting(game), game['inning'], game['top_inning'], len(home),
                            {s: game[s]['score']['R'] for s in ('away', 'home')}, batter=batter['name'], turn=batter['plate_appearances'] - 1, result=result)
                after_play()
        team['inning_runs'].append(team['score']['R'] - start)
        team['lob'] = team.get('lob', 0) + sum(1 for r in on if r)
        field['score']['E'] += random.random() < .08
        game['top_inning'] = not game['top_inning']
        game['inning'] += game['top_inning']
    game['last_half'] = {'inning': game['inning'] - 1, 'top': False, 'next': game['away']['current_batter_index']} if until > 1 else None
