"""Saved graphics: which design, who is on it, and what it says.

A preset holds the choices, not the numbers, so recalling one always shows the latest stats.
"""
import copy
import os
import re
import threading
import uuid

import disk
from sponsors import DEFENSE_ID, FOUL_ID
import manual
import wipes

LINES = 3
STATS_PER_LINE = 3
FOLLOW = {'player': ('@batter', '@pitcher'), 'team': ('@home', '@away')}

# What can be picked, as {pick: the wording on the graphic}
_BAT = {k: k for k in ('AVG', 'HR', 'RBI', 'OPS', 'OBP', 'SLG', 'H', '2B', '3B', 'R', 'SB', 'BB', 'AB', 'G')}
_ARM = {'W-L': 'W-L', 'ERA': 'ERA', 'WHIP': 'WHIP', 'K': 'K', 'BB': 'BB', 'IP': 'IP', 'G': 'G', 'GS': 'GS', 'SV': 'SV'}
_TEAM = {'Record': 'W-L', 'Pct': 'PCT', 'Place': 'PLACE', 'GB': 'GB', 'Streak': 'STREAK', 'Last 10': 'LAST 10', 'Home': 'HOME',
         'Away': 'AWAY', 'Runs': 'RUNS', 'Runs allowed': 'RUNS ALLOWED', 'Run diff': 'RUN DIFF', 'AVG': 'AVG', 'OPS': 'OPS',
         'HR': 'HR', 'SB': 'SB', 'ERA': 'ERA', 'WHIP': 'WHIP', 'Pitching K': 'K', 'Errors': 'ERRORS', 'Fielding %': 'FLD%'}
RECENT = {'last_1': 1, 'last_2': 2, 'last_3': 3, 'last_5': 5, 'last_10': 10, 'last_20': 20}     # games
_LATELY = {'H-AB': '', **_BAT, 'K': 'K'}
_ON_BASE = {'H-AB': '', **{k: k for k in ('AVG', 'HR', 'RBI', 'H', 'AB')}}
CATALOG = {
    'bat': {'season': _BAT, 'last_season': _BAT,
            'career': {k: k for k in ('AVG', 'HR', 'RBI', 'H', '2B', '3B', 'R', 'SB', 'AB', 'G')},
            'today': {'H-AB': '', **{k: k for k in ('HR', 'RBI', 'R', '2B', '3B', 'SB', 'BB', 'K')}},
            **dict.fromkeys(RECENT, _LATELY), 'full': _ON_BASE, 'risp': _ON_BASE, 'other': _BAT,
            'auto': {}},             # whichever of these suits the moment. 'other' is another league's, as typed in
    'pitch': {'season': _ARM, 'last_season': _ARM, 'career': {k: _ARM[k] for k in ('W-L', 'ERA', 'K', 'BB', 'IP', 'GS')},
              'today': {'IP': 'IP', 'K': 'K', 'BB': 'BB', 'H': 'H', 'R': 'R', 'Pitches': 'PITCHES', 'Strikes': 'STRIKES'},
              'last_3': {k: k for k in ('IP', 'ERA', 'K', 'BB', 'WHIP', 'H', 'R', 'G')},
              'other': _ARM,
              'auto': {}},
    'team': {'season': _TEAM, 'last_season': _TEAM, 'today': {'R': 'R', 'H': 'H', 'E': 'E'}},
}


# design: what the operator sees, the words that can be typed over the automatic ones, and the usual sponsor slot
DESIGNS = {
    'slab': ('Player or team slab', (), 'player-lower-third'),
    'text_slab': ('Slab with your own words', (), ''),
    'stats': ('Player stats lower third', (), 'player-lower-third'),
    'info': ('Player info lower third', (), 'player-lower-third'),
    'atbats': ("A batter's at-bats so far lower third", (), 'player-lower-third'),
    'pitchers': ('Starting pitchers', ('title',), ''),
    'matchup': ('Matchup', ('title', 'venue', 'city', 'date'), ''),
    'series': ('Series matchup', ('title', 'line1', 'line2', 'line3', 'line4'), ''),
    'week': ('Players of the week', ('title1', 'title2'), ''),
    'event': ('Event', ('headline', 'date', 'details', 'link'), ''),
    'lineup': ('Starting lineup', (), ''),
    'defense': ('Defensive lineup lower third', (), DEFENSE_ID),
    'coach': ('Head coach lower third', ('role',), 'player-lower-third'),
    'bar': ('Specialty bar lower third', ('headline',), 'player-lower-third'),
    'standings': ('CBL standings full screen', ('title',), 'player-lower-third'),
    'soon': ('Starting soon or rain delay', ('title', 'time', 'line'), 'player-lower-third'),
    'guest': ('Interview lower third', ('name', 'line1', 'line2'), 'player-lower-third'),
    'name': ('Single name lower third', ('name', 'line'), ''),
    'count_corner': ('First pitch countdown, top corner', ('title', 'time'), 'pre-show'),
    'count_bar': ('First pitch countdown, along the bottom', ('title', 'time', 'line'), 'pre-show'),
    'versus': ('Team or player comparison full screen', ('title',), 'player-lower-third'),
    'keys': ('Keys to the game full screen', ('title', *(f'{side}{n}' for side in ('away', 'home') for n in (1, 2, 3))), 'player-lower-third'),
    'around': ('Around the CBL full screen', ('title',), 'player-lower-third'),
    'tape': ('Tale of the tape full screen', ('title',), 'player-lower-third'),
    'bracket': ('Playoff bracket full screen', ('title',), 'player-lower-third'),
    'signoff': ('Sign-off full screen', ('title', 'link', 'handle'), 'player-lower-third'),
    'brb': ('Be right back full screen', ('title', 'line'), 'inning'),
    'opener': ('Show open', ('title', 'venue', 'date'), ''),
    'sting': ('Break bumper', ('title', 'line'), ''),
    'tickets': ('Tickets full screen', ('title', 'call', 'offer', 'link'), 'player-lower-third'),
    'photo': ('Photo full screen', ('title', 'caption'), 'player-lower-third'),
    'bumper': ('Sponsor bumper', (), 'player-lower-third'),
    'crew': ('Two-person lower third', ('name1', 'sub1', 'name2', 'sub2'), 'commentary'),
    'due': ('Due up', (), 'player-lower-third'),
    'change': ('Pitching change', (), 'player-lower-third'),
    'star': ('Player of the game', (), 'player-lower-third'),
    'linescore': ('Linescore', (), 'player-lower-third'),
    'warming': ('Warming up', (), 'player-lower-third'),
    'weather': ('Weather slab', (), 'player-lower-third'),
    'record': ('Record lower third', (), 'player-lower-third'),
    'replay': ('Replay tag', ('word',), 'player-lower-third'),
    'ticker': ('Rain delay ticker', ('title', 'line1', 'line2', 'line3', 'line4'), 'player-lower-third'),
    'player': ('Player full screen', (), 'player-lower-third'),
    'umpires': ('Umpires slab', ('heading',), 'player-lower-third'),
    'leaders': ('Leaders slab', (), 'player-lower-third'),
    'topfive': ('Stats leaders full screen', ('title',), 'player-lower-third'),
    'average': ('Compared to the CBL average slab', (), 'player-lower-third'),
    'teamleaders': ('Team leaders slab', (), 'player-lower-third'),
    'schedule': ('Upcoming schedule full screen', ('title',), 'player-lower-third'),
    'scoring': ('Scoring summary full screen', ('title', 'heading'), 'player-lower-third'),
    'summary': ('Game summary full screen', ('heading', 'note'), 'player-lower-third'),
}

# The part of the 1920 x 1080 screen each graphic fills, for close-up previews: left, top, width, height
VIEWS = {
    'slab': (83, 608, 510, 454), 'text_slab': (83, 608, 510, 454), 'weather': (83, 608, 510, 454), 'stats': (200, 830, 1540, 248),
    'info': (200, 830, 1540, 248), 'atbats': (200, 830, 1540, 248), 'opener': (0, 0, 1920, 1080), 'sting': (0, 0, 1920, 1080), 'crew': (340, 865, 1240, 208), 'event': (350, 745, 1224, 326), 'series': (180, 585, 1560, 456),
    'matchup': (180, 585, 1560, 491), 'lineup': (0, 30, 1920, 1023), 'pitchers': (180, 60, 1560, 955), 'week': (180, 60, 1560, 955),
    'star': (200, 800, 1540, 278), 'change': (200, 760, 1540, 318), 'due': (50, 790, 1820, 288), 'linescore': (200, 780, 1540, 298),
    'warming': (200, 800, 1540, 278), 'player': (160, 90, 1600, 940), 'summary': (160, 90, 1600, 900), 'scoring': (160, 90, 1600, 900), 'schedule': (90, 100, 1740, 880),
    'defense': (110, 665, 1700, 406), 'coach': (160, 850, 1600, 226), 'bar': (195, 850, 1530, 226), 'standings': (160, 90, 1600, 900), 'topfive': (160, 90, 1600, 900),
    'record': (200, 670, 1540, 398), 'replay': (1190, 16, 710, 160), 'ticker': (0, 900, 1920, 180),
    'name': (540, 865, 840, 208), 'count_corner': (1190, 16, 710, 160), 'count_bar': (0, 900, 1920, 180), 'bumper': (0, 580, 900, 500), 'soon': (0, 0, 1920, 1080), 'guest': (160, 850, 1600, 226), 'versus': (160, 90, 1600, 900), 'keys': (160, 90, 1600, 900), 'around': (160, 90, 1600, 900), 'tape': (160, 90, 1600, 900), 'signoff': (160, 90, 1600, 900), 'brb': (160, 90, 1600, 900), 'tickets': (160, 90, 1600, 900), 'photo': (160, 90, 1600, 900), 'bracket': (160, 90, 1600, 900), 'umpires': (83, 508, 510, 554), 'leaders': (83, 508, 510, 554), 'average': (83, 508, 510, 554), 'teamleaders': (83, 508, 510, 554),
}
# These can have the looping background video behind them, in place of the camera
FULL_SCREEN = ('soon', 'standings', 'topfive', 'versus', 'keys', 'player', 'schedule', 'summary', 'scoring', 'lineup', 'pitchers', 'week', 'around', 'tape', 'signoff', 'bracket', 'tickets', 'photo', 'brb', 'opener', 'sting')
MOVING = ('opener', 'sting')      # always over the background video, which brings them on and off, so no wipes
# New Game leaves these up. Anything else is about the game that just ended, and would turn into 0-0 on air
NOT_THE_GAME = ('soon', 'schedule', 'standings', 'around', 'bracket', 'week', 'event', 'weather', 'leaders', 'topfive', 'guest', 'name', 'bar', 'tickets', 'photo')
AROUND_GAMES = 6            # the most that fit
STANDINGS_ROWS = 12         # the CBL has nine teams; this leaves room for more
SCREENS = (1, 2)            # each is its own page and its own vMix input, so two graphics can be up together
# 'season' on these is last season's numbers until there are enough, and 'this_season' is always this one
EITHER_SEASON = ('pitchers', 'standings', 'versus', 'teamleaders', 'leaders', 'topfive')
ONE_SUBJECT = ('slab', 'text_slab', 'stats', 'info', 'player', 'record', 'atbats', 'average')
MOST_STATS = {'stats': 4, 'player': 4, 'record': 1, 'average': 5}
# What has a CBL average to be held against. The first five are used if none are picked
AVERAGES = {'bat': ('AVG', 'OPS', 'HR', 'RBI', 'SB', 'OBP', 'SLG', 'H', '2B', '3B', 'R', 'BB'), 'pitch': ('ERA', 'WHIP', 'K', 'BB', 'IP'),
            'team': ('AVG', 'HR', 'SB', 'ERA', 'WHIP', 'OPS', 'Runs', 'Runs allowed', 'Pitching K', 'Errors', 'Fielding %')}
COMPARE = ('both', 'average', 'home', 'away', 'batter', 'pitcher', 'players')       # who is on the comparison full screen
# What the leaders slab and full screen can rank: {pick: (title, 'bat' or 'pitch')}
LEADERS = {'HR': ('Home Run', 'bat'), 'RBI': ('RBI', 'bat'), 'AVG': ('Batting Average', 'bat'), 'H': ('Hit', 'bat'), 'R': ('Run', 'bat'),
           '2B': ('Double', 'bat'), '3B': ('Triple', 'bat'), 'SB': ('Stolen Base', 'bat'), 'BB': ('Walk', 'bat'), 'OBP': ('On-Base', 'bat'),
           'SLG': ('Slugging', 'bat'), 'OPS': ('OPS', 'bat'), 'W': ('Win', 'pitch'), 'ERA': ('ERA', 'pitch'), 'K': ('Strikeout', 'pitch'),
           'SV': ('Save', 'pitch'), 'IP': ('Innings', 'pitch'), 'WHIP': ('WHIP', 'pitch')}
TEAM_LEADERS = {'bat': ('AVG', 'HR', 'RBI', 'R', 'SB'), 'pitch': ('ERA', 'W', 'K', 'SV', 'IP')}
LEADERS_OF = ('league', 'home', 'away')

# These follow the game, so they work every night without editing
READY_MADE = [
    {'id': 'starting-soon', 'name': 'Starting soon', 'slab': {'design': 'soon'}},
    {'id': 'show-open', 'name': 'Show open', 'slab': {'design': 'opener'}},
    {'id': 'matchup', 'name': 'Matchup', 'slab': {'design': 'matchup'}},
    {'id': 'lineup-away', 'name': 'Away starting lineup', 'slab': {'design': 'lineup', 'side': 'away'}},
    {'id': 'lineup-home', 'name': 'Home starting lineup', 'slab': {'design': 'lineup', 'side': 'home'}},
    {'id': 'defense-away', 'name': 'Away defensive lineup', 'slab': {'design': 'defense', 'side': 'away'}},
    {'id': 'defense-home', 'name': 'Home defensive lineup', 'slab': {'design': 'defense', 'side': 'home'}},
    {'id': 'pitchers', 'name': 'Starting pitchers', 'slab': {'design': 'pitchers'}},
    {'id': 'pitcher', 'name': 'Pitcher on the mound', 'slab': {
        'type': 'player', 'name': '@pitcher', 'lines': [{'kind': 'stats', 'source': 'auto', 'stats': []}]}},
    {'id': 'crew', 'name': 'Commentary', 'slab': {'design': 'crew'}},
    {'id': 'batter', 'name': 'Current batter', 'slab': {
        'design': 'stats', 'type': 'player', 'name': '@batter',
        'lines': [{'kind': 'stats', 'source': 'auto', 'stats': []}]}},
    {'id': 'at-bats', 'name': "Batter's at-bats so far", 'slab': {'design': 'atbats', 'type': 'player', 'name': '@batter'}},
    {'id': 'batter-info', 'name': 'Batter info', 'slab': {'design': 'info', 'type': 'player', 'name': '@batter'}},
    {'id': 'due-up', 'name': 'Due up', 'slab': {'design': 'due'}},
    {'id': 'be-right-back', 'name': 'Be right back', 'slab': {'design': 'brb'}},
    {'id': 'to-break', 'name': 'Bumper: going to break', 'slab': {'design': 'sting'}},
    {'id': 'from-break', 'name': 'Bumper: back from break', 'slab': {'design': 'sting', 'source': 'back'}},
    {'id': 'pitching-change', 'name': 'Pitching change', 'slab': {'design': 'change'}},
    {'id': 'warming-up', 'name': 'Warming up', 'slab': {'design': 'warming'}},
    {'id': 'linescore', 'name': 'Linescore', 'slab': {'design': 'linescore'}},
    {'id': 'player-of-the-game', 'name': 'Player of the game', 'slab': {'design': 'star'}},
    {'id': 'weather', 'name': 'Weather now', 'slab': {'design': 'weather'}},
    {'id': 'forecast', 'name': 'Weather forecast', 'slab': {'design': 'weather', 'source': 'hours'}},
    {'id': 'umpires', 'name': 'Umpires', 'slab': {'design': 'umpires'}},
    {'id': 'leaders-hr', 'name': 'Home run leaders', 'slab': {'design': 'leaders', 'stat': 'HR'}},
    {'id': 'leaders-rbi', 'name': 'RBI leaders', 'slab': {'design': 'leaders', 'stat': 'RBI'}},
    {'id': 'leaders-avg', 'name': 'Batting average leaders', 'slab': {'design': 'leaders', 'stat': 'AVG'}},
    {'id': 'leaders-sb', 'name': 'Stolen base leaders', 'slab': {'design': 'leaders', 'stat': 'SB'}},
    {'id': 'leaders-k', 'name': 'Strikeout leaders', 'slab': {'design': 'leaders', 'stat': 'K'}},
    {'id': 'leaders-era', 'name': 'ERA leaders', 'slab': {'design': 'leaders', 'stat': 'ERA'}},
    {'id': 'top-hr', 'name': 'Home run leaders full screen', 'slab': {'design': 'topfive', 'stat': 'HR'}},
    {'id': 'top-avg', 'name': 'Batting average leaders full screen', 'slab': {'design': 'topfive', 'stat': 'AVG'}},
    {'id': 'top-era', 'name': 'ERA leaders full screen', 'slab': {'design': 'topfive', 'stat': 'ERA'}},
    {'id': 'top-k', 'name': 'Strikeout leaders full screen', 'slab': {'design': 'topfive', 'stat': 'K'}},
    {'id': 'game-summary', 'name': 'Game summary', 'slab': {'design': 'summary'}},
    {'id': 'scoring-summary', 'name': 'Scoring summary', 'slab': {'design': 'scoring'}},
    {'id': 'standings', 'name': 'CBL standings', 'slab': {'design': 'standings'}},
    {'id': 'coach-away', 'name': 'Away head coach', 'slab': {'design': 'coach', 'side': 'away'}},
    {'id': 'coach-home', 'name': 'Home head coach', 'slab': {'design': 'coach', 'side': 'home'}},
    {'id': 'schedule', 'name': 'Upcoming schedule', 'slab': {'design': 'schedule'}},
    {'id': 'sponsor-bumper', 'name': 'Sponsor bumper', 'slab': {'design': 'bumper'}},
    {'id': 'interview', 'name': 'Interview', 'slab': {'design': 'guest'}},
    {'id': 'anthem', 'name': 'Anthem singer', 'slab': {'design': 'name', 'text': {'line': 'National Anthem'}}},
    {'id': 'special-guest', 'name': 'Special guest', 'slab': {'design': 'name', 'text': {'line': 'Special Guest'}}},
    {'id': 'countdown-corner', 'name': 'First pitch countdown (corner)', 'slab': {'design': 'count_corner', 'screen': 2}},
    {'id': 'countdown-bar', 'name': 'First pitch countdown (bottom)', 'slab': {'design': 'count_bar', 'screen': 2}},
    {'id': 'rain-delay', 'name': 'Rain delay', 'slab': {'design': 'soon', 'source': 'delay'}},
    {'id': 'replay', 'name': 'Replay', 'slab': {'design': 'replay', 'screen': 2}},
    {'id': 'ticker', 'name': 'Rain delay ticker', 'slab': {'design': 'ticker', 'screen': 2}},
    {'id': 'record', 'name': 'Record', 'slab': {
        'design': 'record', 'type': 'player', 'name': '@batter',
        'lines': [{'kind': 'stats', 'source': 'season', 'stats': ['HR']}]}},
    {'id': 'team-comparison', 'name': 'Team comparison', 'slab': {'design': 'versus'}},
    {'id': 'compared', 'name': 'Teams and the CBL average', 'slab': {'design': 'versus', 'show': 'average'}},
    {'id': 'batter-average', 'name': 'Batter and the CBL average', 'slab': {'design': 'average', 'type': 'player', 'name': '@batter'}},
    {'id': 'leaders-home', 'name': 'Home team leaders', 'slab': {'design': 'teamleaders', 'side': 'home'}},
    {'id': 'leaders-away', 'name': 'Away team leaders', 'slab': {'design': 'teamleaders', 'side': 'away'}},
    {'id': 'player-interview', 'name': 'Player interview', 'slab': {'design': 'crew', 'source': 'interview', 'sponsor': ''}},
    {'id': 'full-line', 'name': 'Full line lower third', 'slab': {'design': 'bar', 'side': 'league'}},
    {'id': 'keys', 'name': 'Keys to success', 'slab': {'design': 'keys'}},
    {'id': 'series', 'name': 'Series matchup', 'slab': {'design': 'series'}},
    {'id': 'around', 'name': 'Around the CBL', 'slab': {'design': 'around'}},
    {'id': 'around-last', 'name': 'Last CBL results', 'slab': {'design': 'around', 'source': 'last'}},
    {'id': 'tape', 'name': 'Tale of the tape', 'slab': {'design': 'tape'}},
    {'id': 'bracket', 'name': 'Playoff bracket', 'slab': {'design': 'bracket'}},
    {'id': 'sign-off', 'name': 'Sign-off', 'slab': {'design': 'signoff'}},
    {'id': 'tickets', 'name': 'Tickets', 'slab': {'design': 'tickets'}},
    {'id': 'photo', 'name': 'Photo', 'slab': {'design': 'photo'}},
    {'id': 'event', 'name': 'Next home game', 'slab': {'design': 'event'}},
]
# Used every game, so these are buttons on the Graphics page. The rest are in its Extra graphics list.
EVERY_GAME = ('starting-soon', 'show-open', 'to-break', 'from-break', 'at-bats', 'countdown-corner', 'countdown-bar', 'anthem', 'interview', 'sponsor-bumper', 'matchup', 'lineup-away', 'lineup-home', 'defense-away', 'defense-home', 'pitchers', 'pitcher', 'crew', 'batter', 'replay', 'due-up', 'be-right-back', 'linescore', 'warming-up', 'pitching-change', 'umpires', 'player-of-the-game', 'game-summary', 'scoring-summary', 'schedule', 'sign-off')


def _text(value, limit=80):
    return ' '.join(str(value or '').split())[:limit]


def clean(spec):
    """A slab with only the parts we know. Raises ValueError with a message for the operator."""
    out = _clean_words(spec)
    if out['design'] in FULL_SCREEN and out['design'] not in MOVING:
        out.update({way: spec[way] for way in ('wipe_in', 'wipe_out') if wipe_fits(out['design'], way, spec.get(way))})
        if spec.get('video'):
            out['video'] = True
    return out


def wipe_fits(design, way, pick):
    """Whether a graphic can have this wipe of its own. Without one it uses what is set for every full screen."""
    return isinstance(pick, str) and (pick in ('none', 'match') or (pick == 'player' and (design, way) == ('player', 'wipe_in')) or bool(wipes.get(pick)))


def _clean_words(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get('manual'), dict):
        return _clean(spec)
    try:
        out = _clean(spec)              # what live data would show, for switching back
    except ValueError:
        if spec.get('design') not in DESIGNS:
            raise
        out = {'design': spec['design'], 'screen': 2 if str(spec.get('screen')) == '2' else 1, 'sponsor': _text(spec.get('sponsor'))}
    return {**out, 'manual': manual.clean(out['design'], spec['manual'])}


def _people(spec):
    people = [p if isinstance(p, dict) else {} for p in spec.get('people') or []]
    return [{'team': _text(p.get('team')), 'name': _text(p.get('name'))} for p in (people + [{}, {}])[:2]]


def _clean(spec):
    spec = spec if isinstance(spec, dict) else {}
    design = spec.get('design') or 'slab'
    if design not in DESIGNS:
        raise ValueError('Choose a graphic')
    sponsor = _text(spec.get('sponsor', DESIGNS[design][2]))
    screen = 2 if str(spec.get('screen')) == '2' else 1
    if design not in ONE_SUBJECT:
        typed = spec.get('text') if isinstance(spec.get('text'), dict) else {}
        out = {'design': design, 'screen': screen, 'sponsor': sponsor, 'text': {k: _text(typed.get(k)) for k in DESIGNS[design][1]}}
        if design in EITHER_SEASON:
            out['source'] = spec.get('source') if spec.get('source') in ('this_season', 'last_season') else 'season'
        if design == 'bracket':
            out['source'] = 'last_season' if spec.get('source') == 'last_season' else 'season'
        if design == 'versus':
            out['show'] = spec.get('show') if spec.get('show') in COMPARE else 'both'
            if out['show'] == 'players':
                out['people'] = _people(spec)
                if not any(p['name'] for p in out['people']):
                    raise ValueError('Choose a player')
        if design == 'teamleaders':
            out['stat'] = 'pitch' if spec.get('stat') == 'pitch' else 'bat'
            out['side'] = 'away' if spec.get('side') == 'away' else 'home'
        if design == 'ticker':
            out['source'] = 'words' if spec.get('source') == 'words' else 'scores'
        if design == 'around':
            out['source'] = 'last' if spec.get('source') == 'last' else 'tonight'
        if design == 'soon':
            out['source'] = 'delay' if spec.get('source') == 'delay' else 'soon'
            out['behind'] = 'camera' if spec.get('behind') == 'camera' else 'cover'
        if design == 'weather':
            out['source'] = 'hours' if spec.get('source') == 'hours' else 'now'
        if design == 'schedule':
            out['source'] = 'days' if spec.get('source') == 'days' else 'week'
            out['club'] = _text(spec.get('club'))
        if design in ('leaders', 'topfive'):
            out['stat'] = spec.get('stat') if spec.get('stat') in LEADERS else 'HR'
            out['of'] = spec.get('of') if spec.get('of') in LEADERS_OF else 'league'
        if design in ('lineup', 'defense', 'coach', 'bar', 'guest'):
            sides = ('home', 'away', 'league') if design in ('bar', 'guest') else ('home', 'away')
            out['side'] = spec.get('side') if spec.get('side') in sides else 'home'
        if design == 'crew':
            out['source'] = 'interview' if spec.get('source') == 'interview' else 'crew'
        if design == 'coach':
            out['source'] = 'season' if spec.get('source') == 'season' else 'career'
        if design == 'sting':
            out['source'] = 'back' if spec.get('source') == 'back' else 'out'
        if design == 'photo':
            out['source'] = 'fill' if spec.get('source') == 'fill' else 'whole'
        if design in ('event', 'photo'):
            out['image'] = os.path.basename(_text(spec.get('image')))
        if design == 'week':
            out['people'] = _people(spec)
            if not all(p['name'] for p in out['people']):
                raise ValueError('Choose both players')
        return out
    kind = spec.get('type')
    if design in ('stats', 'info', 'player', 'record', 'atbats') and kind != 'player':
        raise ValueError('Choose a player')
    if kind not in FOLLOW:
        raise ValueError('Choose a player or a team')
    out = {'design': design, 'screen': screen, 'sponsor': sponsor, 'type': kind, 'team': _text(spec.get('team')), 'header': _text(spec.get('header'))}
    if kind == 'player':
        name = _text(spec.get('name'))
        if not name:
            raise ValueError('Choose a player')
        if name.startswith('@') and name not in FOLLOW['player']:
            raise ValueError('Choose a player')
        role = {'@batter': 'bat', '@pitcher': 'pitch'}.get(name, spec.get('role'))
        if role not in ('bat', 'pitch'):
            raise ValueError('Choose batting or pitching stats')
        if design == 'atbats' and role != 'bat':
            raise ValueError('Choose a batter')
        out.update(name=name, role=role, number=_text(spec.get('number'), 4), position=_text(spec.get('position'), 6))
        if name.startswith('@'):
            out.update(team='', number='', position='')
    else:
        role = 'team'
        if not out['team'] or out['team'].startswith('@') and out['team'] not in FOLLOW['team']:
            raise ValueError('Choose a team')
    lines = spec.get('lines') if isinstance(spec.get('lines'), list) else []
    out['lines'] = []
    for line in (lines + [{}] * LINES)[:LINES]:
        line = line if isinstance(line, dict) else {}
        if line.get('kind') == 'text':
            out['lines'].append({'kind': 'text', 'text': _text(line.get('text'))})
            continue
        source = line.get('source') or 'season'
        if source not in CATALOG[role] or design == 'record' and source == 'auto' or design == 'average' and source not in ('season', 'last_season'):
            raise ValueError('Those stats are not available here')
        stats = line.get('stats') if isinstance(line.get('stats'), list) else []
        most = MOST_STATS.get(design, STATS_PER_LINE)
        if len(stats) > most or any(s not in (AVERAGES[role] if design == 'average' else CATALOG[role][source]) for s in stats):
            raise ValueError('Pick one stat' if most == 1 else f'Pick up to {most} stats for each line')
        out['lines'].append({'kind': 'stats', 'source': source, 'stats': list(dict.fromkeys(stats))})
    if design == 'player':
        marks = spec.get('marked') if isinstance(spec.get('marked'), list) else []
        out['marked'] = [m for m in out['lines'][0].get('stats', []) if m in marks]
        out['mark_note'] = _text(spec.get('mark_note'), 40)
    return out


def role_of(spec):
    return 'team' if spec['type'] == 'team' else spec['role']


def same_words(text, typed):
    """Whether what was typed is what a graphic says already. None when nothing was typed that it has a place for."""
    typed = {k: v for k, v in typed.items() if k in text}
    return all(_text(v) == text[k] for k, v in typed.items()) if typed else None


class Presets:
    """The saved slabs and the one on now, kept in a file so both survive a restart."""
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self.on_air = set()         # the screens with a graphic up; never saved: a restart must not put a graphic up by itself
        self._data = {'presets': [], 'live': None, 'live_2': None, 'given': [], 'stars': self._clean_stars(None), 'decisions': self._clean_decisions(None), 'warming': self._clean_warming(None), 'innings_done': [], 'coaches': {}, 'bug': self._clean_bug(None)}
        self._read()
        if 'defense-sponsor' not in self._data['given']:
            self._data['given'].append('defense-sponsor')          # new here, so they came with it
        # Each ready-made one is added once, so deleting it is for good
        for p in READY_MADE:
            if p['id'] not in self._data['given']:
                self._data['given'].append(p['id'])
                if not any(q['name'].lower() == p['name'].lower() for q in self._data['presets']):
                    self._data['presets'].append({**p, 'slab': clean(p['slab']), 'every_game': p['id'] in EVERY_GAME})

    def _read(self):
        saved = disk.read(self.path)
        if saved is None:
            return
        given, presets = saved.get('given'), saved.get('presets')
        self._data['given'] = [str(g) for g in given] if isinstance(given, list) and given else ['pitcher'] if saved.get('ready_made') else []
        for p in presets if isinstance(presets, list) else []:
            try:
                # Before each graphic had its own sponsor there was one choice for all
                slab = {**({'sponsor': saved['sponsor']} if 'sponsor' in saved else {}), **p['slab']}
                self._data['presets'].append({'id': str(p['id']), 'name': _text(p['name']), 'slab': clean(slab),
                                              'every_game': bool(p.get('every_game', str(p['id']) in EVERY_GAME))})
            except (AttributeError, KeyError, TypeError, ValueError):
                disk.put_aside(self.path)
        # These used to be this season's stats every time. One left as it came now picks for itself
        for preset, stats in (('batter', ['AVG', 'HR', 'RBI', 'OPS']), ('pitcher', ['ERA', 'W-L', 'K'])):
            if preset + '-auto' not in self._data['given']:
                self._data['given'].append(preset + '-auto')
                for p in self._data['presets']:
                    if p['id'] == preset and p['slab'].get('lines', [])[:1] == [{'kind': 'stats', 'source': 'season', 'stats': stats}]:
                        p['slab']['lines'][0] = {'kind': 'stats', 'source': 'auto', 'stats': []}
        # Defensive lineups had the player lower third's sponsor before the league had one for them
        if 'defense-sponsor' not in self._data['given']:
            self._data['given'].append('defense-sponsor')
            for p in self._data['presets']:
                if p['slab']['design'] == 'defense' and p['slab'].get('sponsor') == 'player-lower-third':
                    p['slab']['sponsor'] = DEFENSE_ID
        self._data['bug'] = self._clean_bug(saved.get('bug'))
        self._data['stars'] = self._clean_stars(saved.get('stars'))
        self._data['warming'] = self._clean_warming(saved.get('warming'))
        self._data['innings_done'] = [n for n in saved.get('innings_done') or [] if isinstance(n, int)] if isinstance(saved.get('innings_done'), list) else []
        self._data['coaches'] = {_text(team): self._clean_coach(c) for team, c in saved['coaches'].items() if _text(team)} if isinstance(saved.get('coaches'), dict) else {}
        self._data['decisions'] = self._clean_decisions(saved.get('decisions'))
        for screen in SCREENS:
            try:
                live = saved.get(self._key(screen))
                if live:
                    self._data[self._key(screen)] = {'preset': str(live.get('preset') or ''), 'slab': clean({**live['slab'], 'screen': screen}), 'item': str(live.get('item') or '')}
            except (AttributeError, KeyError, TypeError, ValueError):
                pass

    @staticmethod
    def _clean_bug(bug):
        bug = bug if isinstance(bug, dict) else {}
        return {'on': bug.get('on') is not False, **{k: bug.get(k) is not False for k in ('homeruns', 'strikeouts', 'milestones', 'finals', 'breaks', 'extras')},
                'corner': bug.get('corner') if bug.get('corner') in ('solid', 'off') else 'faded', 'every_foul': bug.get('every_foul') is True, 'f_sponsor': _text(bug.get('f_sponsor', FOUL_ID)),
                **{k: _text(bug.get(k)) for k in ('sponsor', 'hr_sponsor', 'k_sponsor')}}

    def bug(self, **change):
        """Whether the scorebug is up, what it plays, and its sponsor slots. Saved, so it is still up after a restart mid-game."""
        with self._lock:
            if change:
                self._data['bug'] = self._clean_bug({**self._data['bug'], **change})
                self._write()
            return dict(self._data['bug'])

    @staticmethod
    def _clean_stars(stars):
        stars = stars if isinstance(stars, dict) else {}
        names = [_text(n) for n in stars['names']] if isinstance(stars.get('names'), list) else []
        return {'names': list(dict.fromkeys(n for n in names if n))[:2], 'note': _text(stars.get('note'))}

    def stars(self, change=None):
        """Tonight's player or players of the game. Kept out of the game itself, so Undo leaves them alone."""
        with self._lock:
            if change is not None:
                self._data['stars'] = self._clean_stars(change)
                self._write()
            return copy.deepcopy(self._data['stars'])

    def innings_done(self, add=None, clear=False):
        """The innings whose sponsor has had its bumper, or was skipped. Kept out of the game itself, so Undo leaves them alone."""
        with self._lock:
            done = self._data['innings_done']
            if clear or add is not None and add not in done:
                self._data['innings_done'] = done = [] if clear else done + [add]
                self._write()
            return set(done)

    @staticmethod
    def _clean_decisions(who):
        who = who if isinstance(who, dict) else {}
        return {k: _text(who.get(k)) for k in ('win', 'loss', 'save')}

    def decisions(self, change=None):
        """The winning, losing and saving pitchers picked by hand. '' is worked out from the game, '-' is nobody."""
        with self._lock:
            if change is not None:
                self._data['decisions'] = self._clean_decisions(change)
                self._write()
            return dict(self._data['decisions'])

    @staticmethod
    def _clean_coach(who):
        who = who if isinstance(who, dict) else {}
        def number(key, most):
            text = _text(who.get(key), 6)
            return int(text) if text.isdecimal() and int(text) <= most else 0
        record = re.fullmatch(r'(\d{1,4})\s*-\s*(\d{1,4})', _text(who.get('record'), 12))
        return {'name': _text(who.get('name')), 'since': number('since', 2100), 'record': '-'.join(record.groups()) if record else '', 'year': number('year', 2100)}

    def coach(self, team, change=None):
        """A team's head coach: the name, their first season, and their record before the season it was typed in (year)."""
        with self._lock:
            if change is not None:
                self._data['coaches'][team] = self._clean_coach(change)
                self._write()
            return dict(self._data['coaches'].get(team) or self._clean_coach(None))

    @staticmethod
    def _clean_warming(who):
        who = who if isinstance(who, dict) else {}
        return {'team': _text(who.get('team')), 'name': _text(who.get('name')), 'number': _text(who.get('number'), 4)}

    def warming(self, change=None):
        """Who is warming up in the bullpen, for the graphic."""
        with self._lock:
            if change is not None:
                self._data['warming'] = self._clean_warming(change)
                self._write()
            return dict(self._data['warming'])

    @staticmethod
    def _key(screen):
        return 'live' if screen == 1 else 'live_2'

    def _write(self):
        disk.save(self.path, self._data, indent=1)

    def all(self):
        with self._lock:
            return copy.deepcopy(self._data)

    def live(self, screen=1):
        with self._lock:
            return copy.deepcopy(self._data[self._key(screen)])

    def loaded(self, change=None):
        """What is loaded on the two screens, whether or not it is up."""
        with self._lock:
            if change is not None:
                self._data['live'], self._data['live_2'] = change
                self._write()
            return [self.live(1), self.live(2)]

    def video(self, screen, on=None):
        """Turn the background video behind the loaded graphic on or off, or over with None. The preset keeps its own setting."""
        with self._lock:
            live = self._data[self._key(screen)]
            if not live or live['slab']['design'] not in FULL_SCREEN:
                raise ValueError('Load a full screen graphic first')
            on = not live['slab'].get('video') if on is None else bool(on)
            live['slab'] = clean({**live['slab'], 'video': on})
            self._write()
            return on

    def screens_with(self, preset_id):
        with self._lock:
            return [n for n in SCREENS if (self._data[self._key(n)] or {}).get('preset') == preset_id]

    def save(self, name, slab, preset_id='', every_game=None):
        """every_game=None leaves it as it was."""
        name, slab = _text(name, 40), clean(slab)
        if not name:
            raise ValueError('Give the preset a name')
        with self._lock:
            if any(p['name'].lower() == name.lower() and p['id'] != preset_id for p in self._data['presets']):
                raise ValueError(f'There is already a preset called {name}')
            found = next((p for p in self._data['presets'] if p['id'] == preset_id), None)
            if preset_id and not found:
                raise ValueError('That preset was deleted. Save it as a new one.')
            if found:
                found.update(name=name, slab=slab, every_game=found['every_game'] if every_game is None else bool(every_game))
            else:
                found = {'id': uuid.uuid4().hex[:8], 'name': name, 'slab': slab, 'every_game': bool(every_game)}
                self._data['presets'].append(found)
            self._write()
            return dict(found)

    def say(self, preset_id, words):
        """Type words into a saved graphic, such as a name. One it has no place for is ignored."""
        with self._lock:
            found = next((p for p in self._data['presets'] if p['id'] == preset_id), None)
            words = {k: v for k, v in words.items() if found and k in found['slab'].get('text', {})}
            if words:
                found['slab'] = clean({**{k: v for k, v in found['slab'].items() if k != 'manual'}, 'text': {**found['slab']['text'], **words}})
                self._write()

    def move(self, preset_id, screen):
        """Which screen a preset goes up on from now on. One that is only loaded moves over, but nothing on air is touched."""
        screen = 2 if str(screen) == '2' else 1
        with self._lock:
            found = next((p for p in self._data['presets'] if p['id'] == preset_id), None)
            if not found:
                raise ValueError('That preset was deleted')
            found['slab']['screen'] = screen
            if self.screens_with(preset_id) == [3 - screen] and not self.on_air:
                live = self._data[self._key(3 - screen)]
                self._data[self._key(3 - screen)] = None
                self._data[self._key(screen)] = {**live, 'slab': {**live['slab'], 'screen': screen}}
            self._write()

    def delete(self, preset_id):
        with self._lock:
            kept = [p for p in self._data['presets'] if p['id'] != preset_id]
            gone = len(kept) < len(self._data['presets'])
            self._data['presets'] = kept
            self._write()
            return gone

    def show(self, preset_id='', slab=None, screen=1, item=''):
        """Load a preset, or an unsaved slab, on the screen it is set to. Neither clears the given screen.
        item is where it came from in the rundown."""
        with self._lock:
            if preset_id:
                found = next((p for p in self._data['presets'] if p['id'] == preset_id), None)
                if not found:
                    raise ValueError('That preset was deleted')
                slab = found['slab']
            slab = clean(slab) if slab else None
            screen = slab['screen'] if slab else screen
            # A preset moved to the other screen doesn't stay up on both
            for old in self.screens_with(preset_id) if preset_id else []:
                if old != screen:
                    self._data[self._key(old)] = None
                    self.on_air.discard(old)
            self._data[self._key(screen)] = {'preset': preset_id, 'slab': slab, 'item': item} if slab else None
            if not slab:
                self.on_air.discard(screen)
            self._write()
            return screen

    def find(self, wanted):
        """The id of a preset, from its id or its name."""
        with self._lock:
            for key in ('id', 'name'):
                for p in self._data['presets']:
                    if p[key].lower() == wanted.strip().lower():
                        return p['id']
        raise ValueError(f'There is no preset called {_text(wanted, 40)}')
