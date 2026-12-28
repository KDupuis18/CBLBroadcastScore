"""Weather for the ballpark's city from Environment Canada: conditions now, any alerts, and three hours of
forecast: the hour of first pitch and the two after it, or the next three if there is no first pitch time.

Free, with no key. Their licence asks for a credit wherever it is shown (the 'credit' field).
"""
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

URL = 'https://api.weather.gc.ca/collections/citypageweather-realtime/items/{}?f=json'
# Their code for each city a CBL team has played in
CITIES = {'Barrie': 'on-151', 'Brantford': 'on-86', 'Burlington': 'on-95', 'Chatham': 'on-11', 'Guelph': 'on-5', 'Hamilton': 'on-77', 'Kitchener': 'on-82', 'London': 'on-137',
          'Mississauga': 'on-24', 'Ottawa': 'on-118', 'St. Catharines': 'on-107', 'Toronto': 'on-143', 'Welland': 'on-14'}
CREDIT = 'Data: Environment and Climate Change Canada'
HOURS = 3
REFRESH_SECONDS = 600
RETRY_SECONDS = 60
NOW_GOOD_FOR = 2 * 3600        # an older reading isn't "now" any more

# Our own icons by Environment Canada's code (dd.weather.gc.ca/today/citypage_weather/docs)
ICONS = {
    'sunny': (0, 1), 'partly-cloudy': (2, 3, 4, 5, 22), 'showers': (6,), 'cloudy': (10,),
    'clear-night': (30, 31), 'partly-cloudy-night': (32, 33, 34, 35), 'showers-night': (36,),
    'rain': (11, 12, 13, 28), 'thunderstorm': (9, 19, 39, 41, 42, 46, 47, 48),
    'snow': (8, 16, 17, 18, 25, 26, 38, 40), 'mix': (7, 14, 15, 27, 37),
    'fog': (20, 21, 24), 'haze': (23, 44, 45), 'windy': (43,),
}
ICON_NAMES = {code: name for name, codes in ICONS.items() for code in codes}
ICON_FOLDERS = [os.path.join(os.path.dirname(os.path.abspath(__file__)), 'weather_icons')]
if getattr(sys, 'frozen', False):
    ICON_FOLDERS.insert(0, os.path.join(os.path.dirname(sys.executable), 'weather_icons'))

_lock = threading.Lock()
_city = 'Chatham'
_latest = {}                   # last good reply; kept if the service goes down
_next_try = 0
_hours = {}                    # hour -> forecast. Environment Canada drops an hour once it has passed
GAME_LENGTH = timedelta(hours=6)


def _en(node, *path):
    """The English value at a path, or None if any part of it is missing."""
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    value = node.get('en') if isinstance(node, dict) else node
    return None if value == '' else value


def _time(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00')) if text else None


def _clock(when):
    """8 PM, or 8:20 PM, by this PC's clock."""
    local = when.astimezone()
    minutes = f':{local.minute:02d}' if local.minute else ''
    return f"{local.hour % 12 or 12}{minutes} {'AM' if local.hour < 12 else 'PM'}"


def _number(node, *path):
    value = _en(node, *path)
    return value if isinstance(value, (int, float)) and -1000 < value < 1000 else None


def _text(node, *path):
    value = _en(node, *path)
    return value if isinstance(value, str) else ''


def _degrees(value):
    # Adding 0.0 turns -0 into 0
    return '' if value is None else f'{round(value) + 0}°'


def _wind(wind):
    speed = _en(wind, 'speed', 'value')
    if speed is None:
        return ''
    if not isinstance(speed, (int, float)) or speed == 0:
        return 'Calm'
    gust = _number(wind, 'gust', 'value')
    text = f"{_text(wind, 'direction', 'value')} {speed} km/h".strip()
    return f'{text}, gusts {gust}' if gust else text


def _icon(node):
    """A picture file on this PC, or Environment Canada's own icon if ours is missing."""
    name = ICON_NAMES.get(_number(node, 'iconCode', 'value'))
    for folder in ICON_FOLDERS if name else ():
        path = os.path.join(folder, f'{name}.png')
        if os.path.isfile(path):
            return path
    return _text(node, 'iconCode', 'url')


def _reading(node):
    temp = _number(node, 'temperature', 'value')
    feels = _number(node, 'humidex', 'value')
    if feels is None:
        feels = _number(node, 'windChill', 'value')
    return {'temp': _degrees(temp), 'feels_like': _degrees(temp if feels is None else feels),
            'condition': _text(node, 'condition'), 'wind': _wind(node.get('wind')),
            'icon': _icon(node)}


def first_pitch_time(text, now=None):
    """'19:05' as a full date and time: today's, or last night's while a late game could still be on."""
    try:
        hour, minute = (int(x) for x in text.split(':')[:2])
        now = (now or datetime.now()).replace(tzinfo=None)
        pitch = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except (AttributeError, ValueError):
        return None
    if now < pitch - timedelta(days=1) + GAME_LENGTH:
        pitch -= timedelta(days=1)
    return pitch.astimezone()


def clock(when):
    return _clock(when) if when else ''


def _remember(properties, now):
    for h in (properties.get('hourlyForecastGroup') or {}).get('hourlyForecasts') or []:
        if h.get('timestamp'):
            _hours[_time(h['timestamp'])] = h
    for old in [t for t in _hours if t < now - timedelta(hours=12)]:
        del _hours[old]


def parse(properties, now, start=None, hours=None):
    """Field/value pairs. Every field is always there, blank if unknown, so rows never move."""
    fields = {'location': f'{_city}, ON' if _city else ''}

    current = properties.get('currentConditions') or {}
    seen = _time(_en(current, 'timestamp'))
    if not seen or (now - seen).total_seconds() > NOW_GOOD_FOR:
        current = {}
    reading = _reading(current)
    humidity = _number(current, 'relativeHumidity', 'value')
    fields.update({f'now_{k}': v for k, v in reading.items()})
    fields['now_humidity'] = '' if humidity is None else f'{humidity}%'

    if hours is None:
        hours = {_time(h['timestamp']): h for h in (properties.get('hourlyForecastGroup') or {}).get('hourlyForecasts') or []
                 if h.get('timestamp')}
    if start:
        first = start.replace(minute=0, second=0, microsecond=0)
        coming = [hours.get(first + timedelta(hours=i)) or {} for i in range(HOURS)]
    else:
        coming = [hours[t] for t in sorted(hours) if t > now][:HOURS]
    line = []
    for i in range(HOURS):
        hour = coming[i] if i < len(coming) else {}
        rain = _number(hour, 'lop', 'value')
        values = {'time': _clock(_time(hour['timestamp'])) if hour else '', **_reading(hour),
                  'rain_chance': '' if rain is None else f'{rain}%'}
        fields.update({f'hour{i + 1}_{k}': v for k, v in values.items()})
        if hour:
            line.append(f"{values['time']}: {values['temp']} {values['condition']}")
    fields['forecast_line'] = '   '.join(line)

    alerts = []
    for w in properties.get('warnings') or []:
        expires = _time(_en(w, 'expiryTime'))
        if _en(w, 'type') != 'ended' and not (expires and expires < now):
            alerts.append((_en(w, 'description') or '').title())
    fields['alert'] = '   '.join(dict.fromkeys(a for a in alerts if a))
    updated = _time(properties.get('lastUpdated'))
    fields['updated'] = _clock(updated) if updated else ''
    fields['credit'] = CREDIT
    return fields


def use(city):
    """Whose weather it is. '' for a team whose city isn't known, which has none."""
    global _city, _latest, _next_try
    with _lock:
        if city == _city:
            return
        _city, _latest, _next_try = city, {}, 0
        _hours.clear()


def _fetch():
    global _latest
    city = _city
    try:
        reply = requests.get(URL.format(CITIES[city]), timeout=15)
        reply.raise_for_status()
        properties = reply.json()['properties']
        now = datetime.now(timezone.utc)
        parse(properties, now)      # don't replace a good forecast with an unreadable one
        if city != _city:
            return False            # the city was changed while this was on its way
        _remember(properties, now)
        _latest = properties
        return True
    except Exception as e:
        print(f'[Weather] {type(e).__name__}: {e}')
        return False


def refresh():
    """Fetch in the background when it's time to, so vMix never waits on the weather service."""
    global _next_try
    with _lock:
        if not _city or time.time() < _next_try:
            return
        _next_try = time.time() + RETRY_SECONDS

    def run():
        global _next_try
        city = _city
        if _fetch() and city == _city:
            _next_try = time.time() + REFRESH_SECONDS
    threading.Thread(target=run, daemon=True).start()


def fields(first_pitch=''):
    refresh()
    return parse(_latest, datetime.now(timezone.utc), first_pitch_time(first_pitch), dict(_hours))
