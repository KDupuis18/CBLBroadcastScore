# The web demo

A web address where people can try the scoreboard without installing anything. **Not for a real game:** nothing is kept.

Visitors type a password and choose two teams. Each gets a scoreboard of their own with a practice game under way, and sees the broadcast change as they score. It is deleted when they press **New game**, 45 minutes after their last press, or after four hours.

Turned off: vMix, uploads, email, reports, backups, updates, problem reports and live CBL games. It only asks the CBL and the weather services for anything. Until June it shows last season's numbers.

## Putting it online

It needs a host that runs a Dockerfile, with 2 GB of memory for six visitors at once.

1. Point the host at this repository, the `ready-for-air` branch, and `demo/Dockerfile`, with the top folder as the build folder.
2. Add an environment variable `DEMO_PASSWORD` with 8 characters or more, marked secret. It won't start without one. Don't put it in this repository.
3. Run **one** copy only. A visitor's game is on the copy that started it.
4. If the host asks for a health check, use `/demo/health`.

| Variable | What it does | Usual |
|---|---|---|
| `DEMO_PASSWORD` | What visitors type | none, needed |
| `DEMO_VISITORS` | How many at once. Each uses about 180 MB | 6 |
| `DEMO_IDLE` | Minutes without a press before a game is deleted | 45 |
| `PORT` | Most hosts set this themselves | 8080 |

Everyone uses the same password. Change it on the host and restart to shut people out.

## On a Mac

```
python3 -m pip install -r requirements.txt waitress
DEMO_PASSWORD=choose-one python3 demo/gateway.py
```

Then open http://localhost:8080. It doesn't run on Windows.
