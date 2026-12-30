"""Opens the real scoreboard, looks at its pages and closes it. GitHub runs this on Windows and a Mac before a release."""
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AT = 'http://127.0.0.1:5000'


def get(path):
    with urllib.request.urlopen(AT + path, timeout=20) as answer:
        return answer.read()


said = open(os.path.join(ROOT, 'opened.log'), 'w+', encoding='utf-8')
program = subprocess.Popen([sys.executable, '-u', 'baseball_scoreboard.py'], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=said, stderr=said,
                           env={**os.environ, 'PYTHONIOENCODING': 'utf-8', 'SCOREBOARD_ICON': '1'})
try:
    for _ in range(90):
        try:
            if get('/api/hello').startswith(b'CBL Broadcast Score'):
                break
        except OSError:
            pass
        if program.poll() is not None:
            raise SystemExit('It closed by itself')
        time.sleep(1)
    else:
        raise SystemExit('It did not open')
    for page in ('/', '/setup', '/graphics', '/gameday', '/rundown', '/stats', '/social', '/assets', '/onair', '/scorebug', '/help', '/api/state', '/api/scoreboard.xml', '/api/gameday'):
        print(page, len(get(page)))
except BaseException:
    said.seek(0)
    print(said.read()[-4000:])
    raise
finally:
    program.kill()
