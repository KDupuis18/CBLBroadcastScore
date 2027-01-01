"""Merge a box score into today's player stats.

Only per-player daily stats are ever written here. Balls, strikes, outs, score,
inning and base runners stay under the operator's control.

Rules when the feed and the scoreboard disagree:
  * The feed has more plate appearances: the feed wins.
  * The scoreboard has more (operator is ahead of the feed): keep the operator's
    entry. A feed that has stalled can therefore never erase manual scoring.
  * Same plate appearances, but the feed has fewer R/RBI/SB: wait until the feed
    has updated again and at least HOLD_SECONDS have passed, then accept it.
    The same goes for a pitcher's runs and strikeouts.
  * A player edited by hand is locked and skipped until unlocked.
"""
import re
import time
import unicodedata

HOLD_SECONDS = 60
AB_RESULTS = ('HR', '3B', '2B', '1B', 'K', 'GO', 'FO', 'GIDP', 'ROE', 'FC')
NON_AB_RESULTS = ('BB', 'HBP', 'SAC')
HIT_RESULTS = ('HR', '3B', '2B', '1B')
# Outs by type: from the feed's at-bat list, or the operator if it has none
UNSPECIFIED = ('GO', 'FO', 'GIDP', 'ROE', 'FC')


SUFFIXES = ('jr', 'sr', 'ii', 'iii', 'iv')
# Words that go with the last name: Eduardo De Oleo, Andy St. Gelais
JOINED = ('de', 'del', 'dei', 'di', 'da', 'dos', 'das', 'du', 'la', 'las', 'los', 'le', 'van', 'vant', 'von', 'der', 'den',
          'te', 'ter', 'ten', 'st', 'ste')


def plain(name):
    """Lower-case, accent-free, 'Last, First' turned round. An iPad types O'Farrell with a curly apostrophe."""
    name = re.sub("['’‘`´ʼ]", '', name or '')
    if ',' in name:
        last, first = name.split(',', 1)
        name = f'{last} {first}' if first.strip(' .').lower() in SUFFIXES else f'{first} {last}'
    name = unicodedata.normalize('NFKD', name)
    name = ''.join(c for c in name if not unicodedata.combining(c))
    return ' '.join(re.sub(r"[^a-z0-9 ]", ' ', name.lower()).split())


def bare(name):
    """A plain name without Jr. or III, which some lists leave out."""
    words = plain(name).split()
    return ' '.join(words[:-1] if len(words) > 2 and words[-1] in SUFFIXES else words)


def split_name(name):
    """('Eduardo', 'De Oleo')"""
    words = (name or '').split()
    at = len(words) - 1
    if at > 0 and words[at].rstrip('.').lower() in SUFFIXES:
        at -= 1
    joined = [w.rstrip('.').lower() in JOINED for w in words]
    while at > 1 and joined[at - 1]:
        at -= 1
    if at == 1 and joined[:2] == [True, True]:
        at = 0                      # "De La Rosa" with no first name
    return ' '.join(words[:max(at, 0)]), ' '.join(words[max(at, 0):])


def find_line(player, lines):
    """Find this player's line. Returns None unless the match is unambiguous."""
    name = plain(player.get('name'))
    if not name:
        return None
    exact = [l for l in lines if plain(l['name']) == name]
    if len(exact) == 1:
        return exact[0]
    first, last = split_name(bare(name))
    same_last = [l for l in (exact or lines) if bare(l['name']).split()[-1:] == last.split()[-1:]]
    number = str(player.get('number') or '').strip()
    if number:
        by_number = [l for l in same_last if str(l.get('number') or '') == number]
        if len(by_number) == 1:
            return by_number[0]
    fits = [l for l in same_last if not first or plain(l['name'])[:1] == first[0]]
    return fits[0] if len(fits) == 1 else None


def own_lines(players, lines):
    """[(player, their line or None)]. A line that is exactly one player's name is never given to a teammate with a name like it."""
    named = {plain(p.get('name')) for p in players}
    return [(p, find_line(p, [l for l in lines if plain(l['name']) == plain(p.get('name')) or plain(l['name']) not in named]))
            for p in players]


def rebuild_log(player, inning, half):
    """Rebuild the at-bat log from the counts so the game line matches them."""
    gs = player['game_stats']
    player['at_bat_log'] = [
        {'result': r, 'inning': inning, 'half': half,
         'is_hit': r in HIT_RESULTS, 'is_ab': r in AB_RESULTS}
        for r in AB_RESULTS + NON_AB_RESULTS for _ in range(gs.get(r, 0) or 0)]


def _too_soon(player, feed_version, now):
    """Whether to go on waiting before a number comes down."""
    hold = player.setdefault('live_hold', {'version': feed_version, 'since': now})
    return feed_version == hold['version'] or now - hold['since'] < HOLD_SECONDS


def merge_batter(player, line, feed_version, inning=1, half='top', force=False, now=None, done=False):
    """Apply one batting line. Returns the increases, {} if nothing changed,
    or None if the operator's numbers were kept. Once the CBL has taken them out they are done,
    so a lower line is right: what was scored here since belongs to whoever came in."""
    now = time.time() if now is None else now
    if player.get('stats_locked') and not force:
        return None
    pa = line.get('pa')
    counted = line['ab'] + line['bb'] + line['hbp'] + line['sac']
    pa = max(pa or 0, counted)
    local_pa = player.get('plate_appearances', 0) or 0
    if pa < local_pa and not (force or done):
        return None

    old = {'h': player.get('hits', 0) or 0, 'r': player.get('runs', 0) or 0,
           'rbi': player.get('rbi', 0) or 0, 'sb': player.get('sb', 0) or 0,
           'hr': player['game_stats'].get('HR', 0) or 0}
    new = {k: line[k] for k in old}

    lower = pa == local_pa and any(new[k] < old[k] for k in ('r', 'rbi', 'sb'))
    if lower and not (force or done) and _too_soon(player, feed_version, now):
        return None
    player.pop('live_hold', None)

    gs = player['game_stats']
    counts = {'HR': line['hr'], '3B': line['3b'], '2B': line['2b'],
              '1B': max(0, line['h'] - line['2b'] - line['3b'] - line['hr']),
              'K': line['k'], 'BB': line['bb'], 'HBP': line['hbp'], 'SAC': line['sac']}
    # Without at-bat detail from the feed, keep how the operator recorded other outs
    room = max(0, line['ab'] - line['h'] - line['k'])
    how = line.get('how_out')
    for r in UNSPECIFIED:
        counts[r] = min((how.get(r, 0) if how else gs.get(r, 0)) or 0, room)
        room -= counts[r]
    changed = any((gs.get(k, 0) or 0) != v for k, v in counts.items())

    player['at_bats'], player['hits'], player['plate_appearances'] = line['ab'], line['h'], pa
    player['runs'], player['rbi'], player['sb'] = line['r'], line['rbi'], line['sb']
    gs.update(counts)
    gs['SB'] = line['sb']
    if changed:
        rebuild_log(player, inning, half)
    return {k: new[k] - old[k] for k in new if new[k] > old[k]}


def merge_pitcher(pitcher, line, feed_version, force=False, now=None, done=False):
    """Apply one pitching line. Returns the increase in strikeouts, or None. done: the CBL has a new pitcher in."""
    now = time.time() if now is None else now
    if pitcher.get('stats_locked') and not force:
        return None
    seen = line['outs'] + line['h'] + line['bb']
    local = ((pitcher.get('outs_recorded', 0) or 0) + (pitcher.get('hits_allowed', 0) or 0)
             + (pitcher.get('walks', 0) or 0))
    if seen < local and not (force or done):
        return None
    # A run on a wild pitch or a steal changes none of those, so an older box score looks level
    lower = seen == local and (line['r'] < (pitcher.get('runs_allowed') or 0) or line['k'] < (pitcher.get('strikeouts') or 0))
    if lower and not (force or done) and _too_soon(pitcher, feed_version, now):
        return None
    pitcher.pop('live_hold', None)
    gained = line['k'] - (pitcher.get('strikeouts', 0) or 0)
    pitcher.update(outs_recorded=line['outs'], strikeouts=line['k'], walks=line['bb'],
                   hits_allowed=line['h'], runs_allowed=line['r'], unearned=line['r'] - line.get('er', line['r']))
    # The operator counts the pitches. Taking the feed's count when it is a pitch ahead
    # would count that pitch twice once the operator taps it.
    if force and line.get('pitches'):
        pitcher['pitch_count'] = line['pitches']
        if line.get('strikes'):
            pitcher['strikes'] = line['strikes']
            pitcher['balls'] = line['pitches'] - line['strikes']
    return max(0, gained)
