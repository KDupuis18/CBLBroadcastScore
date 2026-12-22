"""Weather for Chatham, Ontario from Environment Canada: conditions now, the next three hours and any alerts.

Free, with no key. Their licence asks for a credit wherever it is shown (the 'credit' field).
"""
import threading
import time
from datetime import datetime, timezone

import requests

URL = 'https://api.weather.gc.ca/collections/citypageweather-realtime/items/on-11?f=json'
CREDIT = 'Data: Environment and Climate Change Canada'
HOURS = 3
REFRESH_SECONDS = 600
RETRY_SECONDS = 60
NOW_GOOD_FOR = 2 * 3600        # an older reading isn't "now" any more

_lock = threading.Lock()
_latest = {}                   # last good reply; kept if the service goes down
_next_try = 0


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


def _degrees(value):
    # Adding 0.0 turns -0 into 0
    return '' if value is None else f'{round(value) + 0}°'


def _wind(wind):
    speed = _en(wind, 'speed', 'value')
    if speed is None:
        return ''
    if not isinstance(speed, (int, float)) or speed == 0:
        return 'Calm'
    gust = _en(wind, 'gust', 'value')
    text = f"{_en(wind, 'direction', 'value') or ''} {speed} km/h".strip()
    return f'{text}, gusts {gust}' if gust else text


def _reading(node):
    temp = _en(node, 'temperature', 'value')
    feels = _en(node, 'humidex', 'value')
    if feels is None:
        feels = _en(node, 'windChill', 'value')
    return {'temp': _degrees(temp), 'feels_like': _degrees(temp if feels is None else feels),
            'condition': _en(node, 'condition') or '', 'wind': _wind(node.get('wind')),
            'icon': _en(node, 'iconCode', 'url') or ''}


def parse(properties, now):
    """Field/value pairs. Every field is always there, blank if unknown, so rows never move."""
    fields = {'location': 'Chatham, ON'}

    current = properties.get('currentConditions') or {}
    seen = _time(_en(current, 'timestamp'))
    if not seen or (now - seen).total_seconds() > NOW_GOOD_FOR:
        current = {}
    reading = _reading(current)
    humidity = _en(current, 'relativeHumidity', 'value')
    fields.update({f'now_{k}': v for k, v in reading.items()})
    fields['now_humidity'] = '' if humidity is None else f'{humidity}%'

    hourly = (properties.get('hourlyForecastGroup') or {}).get('hourlyForecasts') or []
    coming = sorted((h for h in hourly if h.get('timestamp') and _time(h['timestamp']) > now),
                    key=lambda h: h['timestamp'])[:HOURS]
    line = []
    for i in range(HOURS):
        hour = coming[i] if i < len(coming) else {}
        rain = _en(hour, 'lop', 'value')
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


def _fetch():
    global _latest
    try:
        reply = requests.get(URL, timeout=15)
        reply.raise_for_status()
        properties = reply.json()['properties']
        parse(properties, datetime.now(timezone.utc))      # don't replace a good forecast with an unreadable one
        _latest = properties
        return True
    except Exception as e:
        print(f'[Weather] {type(e).__name__}: {e}')
        return False


def refresh():
    """Fetch in the background when it's time to, so vMix never waits on the weather service."""
    global _next_try
    with _lock:
        if time.time() < _next_try:
            return
        _next_try = time.time() + RETRY_SECONDS

    def run():
        global _next_try
        if _fetch():
            _next_try = time.time() + REFRESH_SECONDS
    threading.Thread(target=run, daemon=True).start()


def fields():
    refresh()
    return parse(_latest, datetime.now(timezone.utc))
