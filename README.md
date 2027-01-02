# CBL Broadcast Score

Baseball scorekeeping and vMix graphics data for CBL broadcasts. Runs on the broadcast PC; score from an iPad or any browser on the same network.

**[Instruction manual](manual.pdf)** (PDF, 29 pages): setup, scoring, graphics, commentators and sponsors, with cards to print. It also opens from **Help** on the scoreboard.

## Install on Windows with one line

Open **PowerShell** from the Start menu, paste this and press Enter. It installs Git and Python if they are missing, downloads the scoreboard to `Scoreboard` in your user folder, puts a shortcut on the desktop and starts it.

```powershell
irm https://raw.githubusercontent.com/kdupuis18/cblbroadcastscore/ready-for-air/install.ps1 | iex
```

**Updates:** the scoreboard looks for a newer version when it starts and every six hours. When there is one, a **New update available** pop-up says which version it is and lists what is new. **Update now** gets it and opens the scoreboard again. **Update later** leaves a bar across the top, and the pop-up comes back the next time the scoreboard is opened. Teams, settings and saved games are kept. Nothing is said or changed during a game or a practice game. **Settings** shows the version you have, when it was released and what is new in it. **All versions**, a small link at the very bottom of Settings, lists every one with its date. **Check for updates** there looks right away, and **Game day > Pre-game check** says if it can't. Update well before first pitch, not right at it.

**Two versions:** everyone gets the `ready-for-air` branch, which only moves when a version has been tried and approved. Work in progress is on `claude/dreamy-cerf-4k551v`. To try that on a spare PC, tick **Settings > Try new versions before they are ready for air**. Untick it to stop; that PC then stays as it is until the ready version catches up. Version numbers come from the top heading of `CHANGES.md`: before a release, add a heading with the next number, the date and a line for each thing people will notice. To release what has been tried, from a copy with nothing else in it: `git push origin origin/claude/dreamy-cerf-4k551v:refs/heads/ready-for-air`.

**Going back:** **Settings > Go back to version…** puts back the version this PC had before its latest update, and so does **Go back to the last version** when you right-click the baseball icon, for when the page itself won't open. An update that doesn't open at all goes back by itself. The version it left isn't offered again until a newer one is out or someone presses **Check for updates**. If someone changed the scoreboard's own files on the PC, it stops and leaves them alone.

**Tests:** GitHub runs every test on Windows and on Macs each time work is pushed (`.github/workflows/tests.yml`). It also opens the scoreboard, updates it, breaks an update on purpose and goes back. Release only when they are green.

**Problems and ideas:** **More > Report a problem or idea** goes to a Google Form that only the scoreboard's maker can read, and a copy is kept in `problem_reports/` on this PC. Without the internet it goes later by itself. A problem includes the score, the pre-game check, the end of the log and which settings are filled in. Passwords, keys, email addresses and links are taken out.

Updating and going back need a copy installed with the line above. Pasting the line again, with the scoreboard stopped, also updates it.

## Start

Needs Python from python.org, 3.11 or newer. Use 3.14 on Windows and 3.13 on a Mac. On 3.15, and on 3.14 with an older Mac, everything works except removing headshot backgrounds.

Double-click **Start Scoreboard (Windows)** or **Start Scoreboard (Mac)** in this folder. The first time, it installs what it needs from the internet. The window it opens can be closed once it says the scoreboard is on.

After that there is a baseball to double-click instead: **Scoreboard** on the desktop, **! Start Scoreboard** at the top of this folder, and on Windows **Scoreboard** in the Start menu too. They are made again if the folder is moved. One you delete from the desktop stays deleted.

The scoreboard then runs from a small baseball icon: by the clock on Windows, in the menu bar at the top of the screen on a Mac.

- **Hover** for the address to type on the iPad.
- **Click** to open the scoreboard in the browser.
- **Right-click** for the commentators' page, the log, and **Stop the scoreboard**.

A grey icon means the scoreboard has stopped. Click it to start again; the game is saved. Windows tucks new icons behind the **^** by the clock, so drag it out once to keep it in sight.

The first time, the computer may ask whether to trust the file. On Windows choose **More info > Run anyway** or **Run**. On a Mac open **System Settings > Privacy & Security** and choose **Open Anyway**. If Windows asks about the network, allow it, or the iPad can't connect. On a Mac, turn off **AirPlay Receiver** in System Settings > General > AirDrop & Handoff, because it uses the same port.

It can also be started without the icon, in a window that has to stay open:

```
python -m pip install -r requirements.txt
python baseball_scoreboard.py
```

The first run opens a four step setup page: your team, your broadcast (name, logo, ticket link, ballpark, weather city), the graphic look, and connections. Only the team is needed. Open it again from **Settings > Broadcast name, logo and graphic look**. After that, every new game opens on **Game setup**.

Settings, team files and saved games stay on this PC (`config.json`, `career_history.json`, `team_library/`, `saved_games/`, `headshots/`, `sponsors/`, `branding/`, `sponsor_report/`, `graphics.json`, `rundown.json`, `playoffs.json`, `ads/`, `ads.json`, `ad_report.json`, `pronunciations.json`, `roster_edits.json`, `other_leagues.json`, `situations.json`, `report_delivery.json`, `reports/`, `problem_reports/`, `backups/`) and are not committed to git. One that is damaged doesn't stop the scoreboard: it opens without it and keeps a copy ending in `.unreadable`.

## Game day

1. **Game setup > Fill from CBL** fills in both teams, lineups, starting pitchers and umpires once the CBL scorekeeper has entered them. Check them against the cards for late changes, and add the two broadcasters.
   - To type a lineup, enter part of a name or a jersey number and pick the player. Choosing a player also sets their number.
2. **Lineup photo** (optional) fills in a lineup from a picture. Check every name against the photo before saving. This needs a key in **Settings > Lineup photo reader**: a free Google Gemini one from aistudio.google.com, or a paid Anthropic one. Gemini is used if both are there. The free plan has a daily limit, and Google may use the photos to improve its products. Without one, the photo is shown beside the fields so you can type from it.
3. Score on the **Game** tab. Every change is saved as you go. If the app or PC stops mid-game, start it again and choose **Resume**.
4. **Controls > New Game** clears the score and today's stats, takes down any graphic about the last game, reads everyone's season and career numbers from the CBL again and reopens Game setup. An unfinished game is kept under **Load Game**. For the second game of a doubleheader the innings and umpires stay filled in.

**Doubleheaders:** the CBL counts each game on its own, but can still be finishing the first when the second starts. After game one press **New Game**. Game setup then has a **Doubleheader** tick, already on, that adds game one's stats to everyone's season and career numbers. Each player switches to the CBL's own numbers once it has game one, so nothing counts twice. **Game day > Pre-game check** says which is in use. With no CBL box score connected, every run in game one counts as earned. Team records and the last-5-games numbers still wait for the CBL.

How a game ends:

- By itself, 15 seconds after the last out or a walk-off, so there is time to put a runner in or press **Undo**. After a walk-off, scoring another pitch means the game goes on.
- **Innings** in Game setup is 9, or 7 for a doubleheader. A tie plays on either way.
- In extra innings each half starts with a runner on second by itself, as the CBL plays it: the player who bats just before the first one up. The run isn't earned if they score. If someone runs for them, make the change as usual, or tap second base to take them off and tap it again to choose another runner. Playoff games start with the bases empty. **Settings > Extra innings start with** turns it off for a game played another way.
- **Controls > End Game** is for one that is called. The final is whatever the score is then.
- **Undo** brings back a game that ended by mistake. Until then, plays are refused.

A few scoring rules:

- **SF** scores the runner from third with an RBI and no at-bat. **SAC** is for bunts; move the runners yourself.
- **K+1B** is a strikeout where the batter reached first on a dropped third strike.
- **GIDP** takes off the runner from first. No RBI is given if a run then scores.
- A base only holds one runner. Move the one ahead first.
- **3rd→Home** gives the RBI to the batter in the last play. For a steal of home or a run with no RBI, tap the runner on third.

**Undo** covers the last 30 steps. A result and the automatic move to the next batter count as one step.

Everything for vMix is under **Settings > vMix**, which stays closed until you want it: the address, the triggers and their input numbers, and the data sources. A red **vMix off** beside the score means vMix was answering and has stopped: it is closed, or its Web Controller is off. A red bar across the top means this iPad has lost its connection to the broadcast PC.

Any number of devices can be open at once. They all show the same game and update every second.

"Not saving" means the game can't be written to disk. **Game day > Pre-game check** says why, and does the same for any other file.

Logos, backgrounds, headshots and videos are uploaded on the **Teams** tab and come back whenever that team is picked. **Already included** on each team's page shows what it has without uploading anything: the CBL's logos, its wordmark, city drawing, replay wipe and broadcast logo. **Replace** uploads your own in its place, and deleting yours brings the original back.

**Special jersey nights:** on the Teams tab, open the team, press **Add a special jersey**, give it a name and two colours, and upload its logo. In Game setup choose it under **Jersey**; every graphic, the scorebug and the vMix files then use it. Anything it has no file for comes from the regular look. Pressing New game goes back to regular. Chatham-Kent's **Maple City** jersey is already included.

## Game day page

**Game day** in the top bar opens a page with a tab for each of these.

- **Pre-game check** marks each thing green, yellow (worth a look) or red (needs fixing): lineups, starters, names not on the CBL roster, headshots, logos, CBL stats, vMix, the scorebug and graphics pages, the iPad, the DashBoard panel if you use one, sponsor logos, ad videos, internet, auto-save, disk space and the last backup.
- **New players** lists who has no CBL stats to show, so you can add some. See **New and returning players** below.
- **Highlights** lists each half inning, run, home run and strikeout as you score it. **Mark this moment** adds anything else; for a Stream Deck button use `/api/highlights/mark?text=Great%20catch`. Undo takes a play back out but leaves marks. **Copy chapters** gives you YouTube chapters to paste into the video's description. Times count from the start of the stream, which fills in when vMix starts streaming while the scoreboard is running; otherwise press **Stream started now** or type the time. Copy the chapters before pressing New Game.
- **Ad breaks** fills a vMix List, or a page in OBS, with the ads for each commercial break and counts what was played. See below.
- **Ad reads** is what the commentators read and when: the inning sponsors, and any others you add.
- **Sponsor report** adds up how often and how long each logo was on the Graphics screens and the scorebug, by game and season, and saves as a spreadsheet. Practice games are left out, and logos placed straight into vMix can't be counted.
- **Playoffs** follows the CBL's playoff games. In one, the Matchup and Series matchup graphics show the round and where the series stands, and **Playoff series** (`/api/scorebug/series`) slides the wins out of the scorebug for 8 seconds. The full-screen **Playoff bracket** is a ready-made preset. From 2027 it follows the six-team format: a best of 3 first round, byes to the semifinals for the top two, best of 7 after that, and no reseeding (1st plays the winner of 3rd and 6th, 2nd the winner of 4th and 5th). Change a round's name or length here. If the CBL hasn't listed tonight's game, choose **Is a playoff game**.
- **Backup** saves presets, rundown, sponsors, teams, logos, uploaded headshots, saved games and settings in one file. Load it on another PC or Mac running the scoreboard to carry on there. Loading backs up that computer first, into `backups/`, and is refused during a game. Keys are never in the file; type them again in Settings.

### Ad breaks

1. Export each ad once, as its own MP4 or MOV, and put it in the `ads` folder beside the scoreboard (or choose another folder on the page). It has to be on the PC that runs vMix.
2. Type each ad's sponsor and how many times it was sold per game. A sponsor owed five 15s and six 30s has two videos, one with 5 and one with 6. Leave Per game blank for anything that can fill spare time, such as team promos.
   - **Dates** can be single days (`May 15+23, June 6`) or a span (`until July 10`, `June 1 to July 10`). Blank is every game.
   - A sold ad whose video isn't in the folder stays on the page as **No video**.
3. In vMix, add an empty **List** input for the ads and choose it on the page. Tick **Load each break by itself**. For OBS, see **OBS instead of vMix**. Everything already in that List is replaced, so don't choose one you fill by hand.

There is a pre-show break, one after each half inning, and one after the game. Bot 2 and Bot 4 start out as **No break**; that can be changed for any half inning and applies to every game. The pre-show ads go into the List once Game setup is saved. After the first pitch of each half inning the next break goes in, ready for your usual button and stinger, and the last one goes in when the game is final. The List is never changed while it is on screen.

If an inning has a logo in the **Inning sponsor** row, or something is added under **Ad reads**, the break before it is planned 15 seconds shorter, so there is time to read the ad with the bumper coming back. The 2nd inning's comes off Bot 1. Nothing is taken off for the 1st, or for an inning with no break before it. Change the 15 under **Ad read**, or set it to 0 to turn it off.

Sold ads are spread evenly over the game, and the rest of the time goes to the fill-in ads, taking turns. A sponsor in the top of an inning sits out the bottom and waits for the next inning, going by the sponsor name you typed, so give all of a sponsor's videos the same name. The break after the game counts as the bottom of the last inning. If a sponsor is owed more ads than there are innings left, one has to run in both halves, and the page marks where. If what was sold doesn't fit in the longest break you set, breaks may run up to 30 seconds longer, and the page says so. It warns you if some still don't fit. Top 9 is kept for making up missed ads, since the game may end there. Any break can be changed by hand.

An ad counts once it has played to its end on air. One you cut away from is marked as cut short and comes back in a later break. A practice game fills the List the same way but nothing goes in the report. The videos themselves are not in a backup.

### Sponsor PDF

When a game goes final, a PDF is saved in `reports/`: a summary by sponsor, every ad break as it aired, a confirmation of ads owed and played with the time each one aired, and the time each logo was on screen. It is updated by itself for the break after the game and the post-show, until the next game is started. A game called early gets its PDF when you press New Game, or press **Make tonight's PDF now** on the Sponsor report tab. Practice games have none. It needs `reportlab`, so run `python -m pip install reportlab` once after updating.

**Sending it to people** is set up under **Settings > Sponsor reports**. Use either or both:

- **A folder.** Install Google Drive for desktop on this PC and sign in, then paste the location of a folder inside your Drive (on Windows, Shift + right-click the folder and choose **Copy as path**; on a Mac, right-click, hold Option and choose **Copy as Pathname**). Every PDF is copied there, and again when it changes. Dropbox and OneDrive folders work the same way.
- **An email** from a Gmail account, which is best made just for the broadcast. Turn on 2-Step Verification for it, make an app password at myaccount.google.com/apppasswords, and type that in, not the account's own password. It is kept in `config.json` on this PC and never put in a backup.

The email goes once per game, after the PDF hasn't changed for five minutes, so the last break and the post-show are in it, and at most 45 minutes after the game. If the scoreboard is closed or the internet is down, it goes the next time both are on. **Send a test** tries what is filled in. The Sponsor report tab says what was sent, and can send it straight away or again.

## Web demo

`demo/` puts the scoreboard at a web address with a password, so people can try it without installing it. Each visitor gets a practice game of their own. It is not for real games. See `demo/README.md`.

## Practice game

**Game setup > Practice game** starts a rehearsal with real CBL rosters, from first pitch or the top of the 5th or 9th. Lineups typed in Game setup are used; the rest are picked from the rosters. Everything before the inning you start in is made up.

Score it like any night: balls, strikes, outs and runners. Tap **In play, out** or **In play, safe** for a ball in play and the batter's line is made up to match, arriving the way the CBL's would. The result buttons (1B, K, HR) still count exactly as pressed. Everything on air and in vMix works as usual, so don't practise on a live stream.

The rest of the league plays too. Three made-up games between the other teams go on while you practise: one in the late innings, one in the early innings and one that starts five minutes in. They run at a minute for each half inning, so you can see scores change and games go final on the scorebug, the ticker, **Around the CBL** and in vMix. **Last CBL results** has made-up finals as well. The CBL's own scores are back when you end practice.

Nothing is saved. **End practice** throws it away and puts back the game that was set up before. It can't be started while a real game is under way.

## Headshots

A photo you upload is used first. Otherwise it is the CBL's newest one: this season's, or an older one until the CBL adds it. A player with no photo gets a grey outline of a person.

Backgrounds are removed on this PC, free, with no account. The first time, it downloads two models (220 MB) in the background. After that each photo takes a few seconds, starting when Game setup is saved, and is kept in `headshots/`. Every finished photo is 1000x1000 pixels, filled by the player from just above the hat, so some shoulder or jersey may be cut off. Until a photo is done, the file gives the original.

Photos come from the Teams tab first, then the CBL. To replace a poor cut-out, upload a photo on the Teams tab with the player's name as its label. One that already has a clear background is left alone.

## Graphics page

Open `http://<this PC's IP>:5000/graphics`. It has five tabs:

- **On air** is for game time. Tap a graphic to load it; **Show** and **Hide** put it on and off air. They are sorted into before, during and after the game, with the rest under **More graphics**. **Tonight** has the pitcher warming up, the player of the game and the pitchers of record.
- **Make or edit** is where you pick a graphic, fill in what it asks for and save it as a preset. **Open** changes one you have, as does **Edit** under a loaded graphic. Tick **Use every game** to keep it with the main buttons. The screen, background video and wipes are under **More options**.
- **Scorebug and wipes**, **Sponsors** and **Stream Deck** are mostly set once.

A green dot on the On air tab means a graphic is up. The preview is the real graphic.

**Due up** shows the next three batters, and switches to the other team once the third out is in. Between innings it opens with both teams' runs, hits, errors and left on base and rolls out into who is due up; once the next half starts it is due up alone. **Pitching change** fills in when you change pitchers on the scoreboard. When a game goes final, the scoring page suggests a player of the game from the home team, going by their stats; keep it, pick someone else, or choose **Not now**. **Controls > Player of the Game** opens it again. It can also be chosen under Tonight; the list shows what each did in tonight's game, and the choice clears when a new game starts.

**Linescore** shows runs by inning with runs, hits, errors and left on base. The half inning being played is lit up, and extra innings squeeze in. To fix an inning, open Linescore under Controls on the scoreboard.

**Weather** is the slab with the weather in Chatham from Environment Canada: **Weather now**, or **Weather forecast** for the hour of first pitch and the two after it. Their licence asks for the credit that is on its tab.

**Player full screen** is one player with their photo and up to four stats. Under **Arrow**, tap a stat to mark it, such as for a career high; you decide which ones are.

**Umpires** shows whoever is filled in under Umpires in Game setup, so three or four both fit.

**Leaders** is the top five in the CBL, or on either of tonight's teams, in any of 18 stats. The six ready to use are home runs, RBI, average, stolen bases, strikeouts and ERA. Rate stats need 3.1 plate appearances or one inning for each team game. Batters in tonight's game have tonight added.

**Game summary** is for the post-game show: the final score, the winning and losing pitchers, the save, and each team's best bats. The pitchers are worked out from who was in when the lead last changed. Each run is charged to the pitcher who put that runner on, even after a pitching change, so a pitcher who leaves the go-ahead runner on base takes the loss. The count carries over when a pitcher is changed in the middle of an at-bat, and a walk goes to the pitcher who left if the count was 2-0, 2-1, 3-0, 3-1 or 3-2. A pinch hitter takes over the count too, and if the batter they replaced left with two strikes, a strikeout goes to that batter. Check them under **Pitchers of record** on the Graphics page, and change any the official scorer sees differently.

**Scoring summary** lists every play that brought in a run: the inning, who did it, what it was and the score after it. It builds itself from what is scored on the iPad. With the CBL box score connected, an **In play** says Brings in a run until the CBL posts what it was. More than 8 plays go in two columns, and past 16 the busiest innings share a line. A run added by hand shows the team's name. It works in a practice game too.

**Upcoming schedule** is a week of games with home games in the team's colour. The week moves on by itself once it has no games left. Games and results come from the CBL, theme nights from the schedule sheet, and it can be any CBL team.

**Warming up** shows the pitcher chosen under **Warming up** on the Graphics page. It goes off by itself once they come in.

These two replace the old `linescore.html` and `warming-up.html` pages, and the Preshow tab with its `highlight.html` is gone. Take those browser inputs out of vMix.

| Graphic | Fills in by itself |
| --- | --- |
| Player or team slab | Whoever is batting or pitching, or anyone you pick, with their stats |
| Slab with your own words | The player or team; you type the lines |
| Player stats lower third | Four stats for the batter, pitcher or anyone you pick |
| At-bats lower third | What the batter has done each time up in this game, such as Single, Strikeout, Double, with the inning under each and their day so far above. Up to the last four |
| Current batter | Picks its own four stats for each batter. See **Current batter** below |
| Player info lower third | Height, weight and hometown from the CBL. It won't show for a player the CBL has none for |
| Starting pitchers | Both starters from Game setup, with ERA, IP, K, BB, WHIP and GS |
| Starting lineup | The batting order and each starter on the field at their position, from Game setup. One preset for each team |
| Defensive lineup lower third | Whoever is in the field now, with photos: the outfield left to right, the infield 8 seconds later, then the catcher, pitcher and DH. It goes off by itself 8 seconds after that, or sooner if you hide it. One preset for each team |
| Starting soon or rain delay | **Starting soon** counts down to first pitch in Game setup, or to a time you type, then says Moments Away. **Rain delay** shows the inning and score, or Stand By before the game; type a time to show when play is expected back. It covers the camera unless you choose to let it show |
| Sponsor bumper | A sponsor's logo in the bottom left corner, in the home team's colours |
| Single name lower third | One name in the middle, like the commentary graphic. **Anthem singer** and **Special guest** are ready made; type the name |
| First pitch countdown | Counts down to first pitch in Game setup, with the logo from the **Pre-show** sponsor slot. **Top corner** is a pill with the logo on its right. **Along the bottom** is a bar that lower thirds sit on top of. Both are on screen 2, say Soon at zero, and go off by themselves when the first pitch is scored |
| Replay tag | One word in the top right corner while a replay runs, so the score stays in view. Add `/api/slab/toggle?preset=replay` to your replay button on the Stream Deck: one press brings it up and the next takes it off. On screen 2 |
| Rain delay ticker | Words that run along the bottom: up to four messages you type, then the score here and the other CBL games. A change comes in the next time around, without a restart. On screen 2, so lower thirds can sit above it |
| Record lower third | A player, the record and its number, with the photo standing above the panel. You decide what is a record: the CBL doesn't publish them. The words go by the season you pick (single season, career, single game) until you type your own |
| Interview lower third | The team's logo, or the CBL's; you type the name and one or two lines |
| Team or player comparison full screen | Both teams' record, last 10, runs per game, average, home runs, stolen bases and ERA, with the better one in the team's colour. **Compare** adds the CBL average under each stat, or sets one team, the current batter or pitcher, or any one or two players against it. This season or last |
| Compared to the CBL average slab | One player or team, up to five stats, with the CBL average beside each. Numbers better than average are picked out. For players, AVG, OBP, SLG, OPS, ERA and WHIP are the whole CBL together; counts such as home runs are the average of players with 3.1 plate appearances (or an inning pitched) for each team game. For teams it is the average of the CBL's teams |
| Team leaders slab | One team's best in AVG, HR, RBI, runs and steals, or ERA, wins, strikeouts, saves and innings. **+1** after a name means one more player is tied |
| Keys to the game full screen | Nothing but the teams: type up to three points for each. Change them for each game |
| Head coach lower third | The head coaches of all nine CBL teams are filled in, as of December 2026. Type a name, first season or earlier record to change one and it is remembered for that team; the season count and all-time regular season record then keep up by themselves. Under **Record to show**, choose all-time or this season. 2020 isn't counted, because the league didn't play |
| Specialty bar lower third | The team's logo, or the CBL's; you type the line |
| Around the CBL full screen | The other CBL games today, with scores and innings that keep up, or every result from the last day games were played. Up to six games. One preset for each |
| Tale of the tape full screen | Whoever is batting against whoever is pitching: photos, height and weight if the CBL has both, season numbers, and what each has done today. Last season's numbers stand in until this season has some |
| Be right back full screen | The score, the inning, the next three batters with what they have done today, and the inning sponsor. For a break with no ads, an injury or a camera problem. Due up stays off while it is on, and the next pitch takes it off by itself |
| Show open | One team, the other, then the two together with the ballpark and date, over the moving background. It lasts about 12 seconds and goes off by itself |
| Break bumper | **Going to break** says We'll Be Right Back with the score, and stays up until the break is rolled. **Back from break** says Welcome Back and goes off by itself after about 6 seconds. The next pitch takes either one off |
| Tickets full screen | A QR code that opens your ticket link from Settings, with your next home game beside it. Type another web address and the code changes with it. You can add a price or an offer. Leave it up for at least 15 seconds so people have time to scan it, and scan it yourself once before a game |
| Photo full screen | Nothing: upload any picture and type a caption. **Show the whole photo** puts a soft copy behind one that is a different shape, and **Fill the frame** trims the edges. Save each photo as its own preset |
| Sign-off full screen | Thanks for Watching, the score, your next home game with its theme night, and the ticket address. Type your social handle once and save it with the preset |
| CBL standings full screen | Every team with logo, record, percentage, games back, last 10 and streak. Tonight's two teams are highlighted. Once teams have played 30 games, a line goes under the last one in the playoffs and an **x** beside each that has clinched. **Game day > Playoffs** has how many make it. This season or last |
| Stats leaders full screen | The top five in any stat with their photos, for the CBL or one team. Anyone on either of tonight's teams has their number lit up. Someone who has moved since last season says **Now with** their new team. This season or last |
| Matchup | Teams, records, stadium, city and date |
| Series matchup | Teams, records, the season series, the all-time series, the last meeting and each team's last 10. Both series count regular season games only. All-time is our record up to 2026 (`ALL_TIME` in `baseball_scoreboard.py`) plus the CBL's results since |
| Players of the week | Nothing: choose the two players |
| Event | The next home game and its theme from the schedule sheet, until you type a headline |
| Commentary lower third | The names and roles in Game setup. Type an Instagram name starting with @ as the role to get the icon |

**Current batter** picks the first of these that fits. A cold bat is shown like a hot one.

1. First time up: this season. With fewer than 15 at-bats this year it is last season, then career.
2. Bases loaded, for anyone with 5 at-bats there this season or last.
3. Close to one of the milestones listed under **Milestones** below: that total first, with how many to go. Close is something they could do tonight: 1 home run, 1 stolen base, 2 hits or 3 RBI away (5 strikeouts for a pitcher, on the stats page).
4. Runners in scoring position from the 7th on, within three runs, for anyone with 10 at-bats there.
5. Hitting .400 or better, or .150 or worse, over the last 5 games: those games.
6. Anything else: today, hits or no hits.

Numbers 2 to 5 each come up once a game for each player. The Graphics page says what it picked and why before it goes on air, with buttons to show something else for that batter only. It doesn't change by itself while it is up. To always show the same stats, edit the preset and choose them in place of Automatic.

**Batter lower third** on the Game tab sets what **Current batter** shows, and the `currentbatter` file with it. The choice stays for every batter until it is changed, and changes the graphic at once if it is up.

- **Automatic**: the list above. The line underneath says what it picked and why.
- **This season**, **Last season**, **Career** and **Today**: up to four stats. Each remembers the ones picked for it.
- **Last games**: the last game, or the last 2, 3, 5, 10 or 20, not counting today. With fewer games than that it says how many there were.
- **Player info**: height, weight and hometown, on the player info lower third.

If the CBL has nothing for a batter, such as no games yet this year, the automatic pick is shown and the panel says so. The buttons on the Graphics and Rundown pages still change it for one batter only. **Full** and **Single line** only send commands to a title made in vMix.

**Pitcher on the mound** does the same.

1. First inning they work, starter or reliever: this season. With fewer than 5 innings this year it is last season, then career.
2. Within 5 strikeouts of a milestone: that total first.
3. An ERA of 2.25 or lower, or 8.50 or higher, over the last 3 games (at least 9 innings): those games.
4. Anything else: today's innings, strikeouts and pitches.

Numbers 2 and 3 each come up once a game. While it is up it can only change when the next inning they work starts. The slab shows three stats; on the lower third there is a fourth.

The same reason and buttons are on the Rundown page, above the template data, for the selected item, or for what is on air when the selected item isn't one of these.

The last 1, 2, 3, 5, 10 and 20 games, bases loaded and runners in scoring position can also be picked for any batter on the slab, lower third or full screen, and the last 3 games for a pitcher. They count games before today. The CBL has base runners from 2026 on, except for its first few games.

Anything typed replaces the automatic words. Showing a graphic takes out the one already on that screen.

**To try it without vMix**, open `http://localhost:5000/onair1` in a browser and press F11. It is blank until something is on air.

**In vMix:** Add Input > Web Browser, `http://localhost:5000/onair1`, 1920 x 1080. Leave it on an overlay all game. It is see-through and shows nothing until a graphic is on.

**Scorebug:** add `http://localhost:5000/scorebug` as its own Web Browser input, 1920 x 1080, on its own overlay. It follows the scoreboard: runs, bases, inning, outs, count, the pitcher with pitch count and the batter with today's line. It is up from the start; hide it from the Graphics page or with `/api/scorebug/toggle` (also `/show`, `/hide`), and choose its sponsor slot there. It uses a team's **Alternate logo** from the Teams tab if there is one, otherwise the CBL's logo for dark backgrounds. If the scoreboard stops, the last score stays up.

**Background video:** full screen graphics can have a looping video behind them in place of the camera. It is in the Barnstormers TV colours. Blades cross the screen and bring it in, the Barnstormers TV logo comes up, the graphic opens on top, and it all leaves the same way. Choose it under **Background video** when you make a graphic (off unless you turn it on), or tick it under the screen on the left to change only what is loaded now. It works for Starting soon, Standings, Team comparison, Keys to the game, Player full screen, Schedule, Game summary, Starting lineup, Starting pitchers and Players of the week. Two graphics in a row that both have it change over without the video leaving.

**Graphic looks for other teams:** each folder in `looks/` is one look, and the setup page lists every one it finds. For a team it wasn't made for, the backgrounds, blades and posts change to that team's colours, and its broadcast logo is used in place of Barnstormers TV. A team without one gets the CBL logo (`looks/cbl`). A look folder holds:
- `look.json`: `name`, `about`, `team` (such as `LONDONMAJORS`), and that team's own `network`, `tickets` and `ballpark`.
- `logo.png` (that team's broadcast logo, for dark backgrounds), `logo-light.png` (for light ones, if it needs another), `cover.jpg` and `film.webm` (the full screen background), `preview.jpg` (the setup page picture).
- `scorebug.html` or `onair.html`, if the look has its own, with their pictures and lettering in `art/`. Anything left out comes from `looks/barnstormers`.
- In `look.json`, if the look needs them: `views` (the part of the screen each graphic fills, for the previews), `bug` (the shape of the scorebug preview), `plays` (`bb`, `dp`: walks and double plays its scorebug has an animation for), `corner` (its scorebug shows the broadcast's logo in the corner), `colour` (for that team's posts and report) `dark_logos` (use each team's logo for dark backgrounds), `clears` (the graphics its scorebug slides away for) and `strips` (the ones that open inside the scorebug itself).

**The CBL look** (`looks/league`) is for any team: the league's black, white and red on worn jersey cloth, with each team's part in its own colours and a line drawing of its city's landmarks behind the full screens (`art/city-<TEAM>.webp`, or a ballpark for a team without one; the photos they were drawn from are credited in `art/CITIES.md`). Setup starts every team on it that has no look of its own. The scorebug sits in the bottom right corner, or the top left: choose on the setup page or the Graphics page. At the bottom, lower thirds fit beside it, whatever slides out of it opens upwards, and it slides away by itself while a wide graphic (matchup, series, defence, line score, countdown bar) or a full screen is up. In `look.json`: `league` marks the look for teams without their own, `place` is the usual corner, `clears` the graphics it makes way for, and `views_top` the previews with it at the top.

**CBL Look 2** (`looks/league2`) is a second look for any team, picked on the setup page: two strips of jersey cloth and a round metal dial in the top left corner, with the league's woven tag on the seam. Bases, inning and count are inside the dial, and the three outs light up around it. Strikeouts, fouls, out of town scores, due up and the line score hang below the scorebug, so the score is never covered. A home run or milestone covers it in the team's cloth while the dial turns over to the league's pin, and the dial also turns over between innings. The other graphics are dark frames with cloth set into them. The cloth, metal and lights are pictures in `art/`; `art/cloth.js` dyes the cloth in each team's colour and sews on its logo as the page opens, so new teams, logos and special jerseys need nothing made for them. Its lettering is Bug Sans, a renamed cut of Mona Sans, a free typeface (licence in `art/OFL.txt`).

**The Majors TV look** (`looks/majors`) is London's: navy panels with the city map and skyline, white borders and light blue, and CBL graphics in black and red. It has its own scorebug, stacked in the top left corner, where home runs, strikeouts, walks, double plays, fouls and milestones play over the bug. Walks and double plays can be turned off with **Play walks and double plays in the scorebug** on the Graphics page. The broadcast's logo sits in the top right corner while the scorebug is up, see-through, solid or off (**Logo in the top right corner**), and makes way for a replay tag, the corner countdown or a full screen graphic. Every graphic is in this look, with the same buttons, presets and sponsor slots. Its lettering is Archivo, a free typeface (licence in `art/OFL.txt`), in place of the one in London's own templates. To use another, put the font file in `art/` and change the `@font-face` lines at the top of the two pages.

**The Cable 14 look** (`looks/cable14`) is Hamilton's, drawn to match the station's own package: navy, chrome and bright blue, one long scorebug along the bottom, and full screens that stand on a lit studio floor over the live picture. The scorebug's tiles roll through chrome. A home run spells out the city, the nickname and HOME RUN on an LED panel, then the score rolls over. Batter stats and at-bats open inside the scorebug, and it slides away by itself for any other lower third or a full screen. Like the station's, it has no pitcher or batter line. It comes with Cable 14's own logo. An all-white logo uploaded on the setup page is shown in navy on the white plates and stays white in the corner. Its lettering is Inter, a free typeface (`art/Inter-LICENSE.txt`).

**The Barnstormers TV look:** the red, gold (`#d0ad73`) and charcoal, and the 20 degree slant, are the same in the background, the replay wipe and the end caps of every graphic and the scorebug. Team colours are only used to say which team something is about.

**Home runs** play inside the scorebug for about 15 seconds when HR is pressed: the team's script, the kind of home run, the sponsor with the batter and season total, then the runners come around and the score counts up. Undo stops it. Behind it is the team's logo, faded; the Barnstormers have the K design from their own. The colours are the team's two colours from the Teams tab, and the nine CBL teams' wordmarks come with the scoreboard in `wordmarks/`. A **Script or wordmark** file on the Teams tab is used instead if there is one; a team with neither gets its name in letters. While this is on, the vMix home run input is not played. Untick **Play home runs in the scorebug** on the Graphics page to go back to it.

**Strikeouts** play for about 7 seconds in the grey part of the scorebug, so both scores can still be read, when a strikeout is scored (K, K+1B or a third strike), in the pitching team's colours: STRIKEOUT, then the strikeout sponsor with the pitcher and their strikeouts in this game, going up by one. Undo stops it, and it has its own sponsor slot and checkbox.

**Foul balls** can have a sponsor. Upload the logo to the **Foul balls** slot on the Graphics page and it plays by itself: FOUL BALL, then the logo on white, about 3 seconds in the grey part of the scorebug in the batting team's colours. It plays on the first foul of each at-bat, or on every one if that is ticked under Scorebug, and never cuts off a home run, strikeout or milestone. It is counted in the sponsor report. With no logo in the slot nothing plays there, and the vMix foul ball input is used as before.

**Milestones** never play by themselves. A bar at the bottom of the scoreboard page asks first, with **Play it** and **Skip**, and stays until you answer (for 10 minutes at most). They then play for about 7 seconds in the scorebug in the team's colours: the number, the player and what it was, such as Career Hits or Single Season Home Run Record. After a home run or strikeout it waits for that to finish. It asks about franchise records and these only: career 50 home runs and every 25 after, and every 100 RBI, 100 hits, 50 stolen bases and 100 strikeouts; in a season, every 10 home runs, 50 RBI, 20 stolen bases and 50 strikeouts. Change them at `BIG_MILESTONES` in `baseball_scoreboard.py`. Smaller ones still show on the scoreboard page only. Set one by hand under **Milestones** on the Controls tab, which plays it straight away, or turn them off on the Graphics page. Career milestones need the career files loaded in Settings. The franchise records are the Barnstormers' own, so they are only checked when the Barnstormers are the home club. They are listed at `FRANCHISE_RECORDS` in `baseball_scoreboard.py`; change them there when one falls.

**Out of town scores** make the scorebug longer: its end slides out to the right with the inning on it, and the scores open up behind it. Point a Stream Deck button at `/api/scorebug/scores`: each of today's other games that has started shows for 5 seconds, games being played first and then finals, and it closes by itself. Press it again to close it early. Nothing comes out if no other game has a score. Scores come from the CBL about every 45 seconds.

**When another game goes final**, the iPad's Game tab and the Graphics page say so for ten minutes, or until you answer. **Show it** slides out that one game for 8 seconds. It only asks while the scorebug is up, and not about games that were over before the scoreboard was opened. Untick **Ask to show other CBL games in the scorebug when they go final** to turn it off.

**Due up** (`/api/scorebug/due`) and **hits, errors and left on base** (`/api/scorebug/line`) slide out of the scorebug the same way, for 10 and 8 seconds. Press again to close early; pressing a different one swaps to it.

**Going to break:** 3 seconds after a half inning ends the scorebug goes off and Due up comes on. If a strikeout, home run, double play or milestone is still playing in the scorebug, it finishes first.

**Break roll-out:** press **Break roll-out** on the Graphics page, or `/api/break-out` from a Stream Deck. Your team's wipe stops on its logo, turns into your broadcast's logo, holds, and goes to black in about 5 seconds. Everything else comes off underneath it. If a List is chosen on the Ad breaks page, vMix then cuts to it and plays it. If not, it stays black until you change what is on the program, for up to 10 seconds. In OBS, switch to the Ads scene while it is black. Under **Scorebug and wipes** you can preview it, choose another wipe, turn the sound effects off, and stop it from starting the ads. The sound comes from the browser input for screen 1, so that input's audio has to be on. Without a broadcast logo of your own, the team's logo holds. A pitch, **Clear** or **Everything off now** stops it.

**Rolling it yourself:** point the Stream Deck button that rolls the break at `/api/roll-break` as well: every graphic and the scorebug disappear at once, with no animation. The scorebug comes back with the first pitch or play after that, or sooner with `/api/scorebug/show`. Undoing the third out puts everything back. Nothing happens when the game is over, and it can be turned off under Scorebug on the Graphics page.

## League assets

**Graphics > League assets** (`/assets`) has the replay wipes: two for the CBL and one for each team, with its own logo and a move of its own. Tap one to see it. Choose **vMix** or **OBS** at the top and the page gives the right file, the cut point and the steps to add it. Below are the CBL logo, wordmarks and city drawings as see-through PNG files.

- vMix gets a folder of numbered pictures for its **Image Sequence / Stinger** input. OBS gets a WebM for a **Stinger** transition.
- The files are in `wipes/`: `<id>.webp` (30 frames a second, which the vMix pictures are made from), `<id>.webm` (60 frames a second, for OBS and the on-air pages), `<id>.jpg` and `wipes.json`, the list. To change a wipe, replace its files and its `cut` and `length` in milliseconds.

Full screen graphics can use them too. **Graphics > Scorebug and wipes** sets what they all come on with and go off with. **Match the graphic** uses the wipe of the team a graphic is about (player, lineup, schedule; Starting Soon and Sign Off use your own team's) and the CBL's for the rest. To give one graphic its own, open it under **Make or edit > More options** and set **Comes on with** and **Goes off with**; it is saved with the preset and works from the rundown and the Stream Deck too. The on-air page plays the wipe itself (`wipe.js`, shared by every look), so nothing is set up in vMix or OBS. Going from one full screen to another uses one wipe. If a wipe can't play, the graphic uses its own animation. In vMix, put the on-air pages on a higher overlay than the scorebug, or the scorebug shows on top of the wipe.

**A wipe of the player.** Set **Player full screens come on with** to "A wipe of the player" and the Player full screen comes on with a wipe made from that player: their photo cut out in front, a faded close-up behind, their name, number, position, logo and team colours. It is drawn as it plays, so there is nothing to make for each player. **Preview the wipe**, under Clear, plays it before it goes on air. Changing only the numbers of a player who is already up doesn't play it again.

- Upload action photos on the **Teams** tab, under **Roster**, which shows who still needs one. Choose or drop a pile of photos, or a folder of them: files named after the player are matched, and you check the names before anything is uploaded. Naming one by hand works too: type **Action photo**, with the player's name as the label. The background comes off on this PC, and other people and a ball in the air are left out. Use the biggest file you have, with all of the player in the picture. PNGs that are already cut out are left alone.
- The newest photo goes in front and the one before it is the close-up. With one, the close-up is the headshot. With none, the headshot is used for both. With no photo at all, the graphic comes on like the others.

## OBS instead of vMix

Scoring, the scorebug, every graphic, the Stream Deck addresses, the rundown, social posts and the reports work the same. They come from the scoreboard, not from vMix.

1. Add three **Browser** sources, 1920 x 1080, above the cameras: `http://localhost:5000/scorebug`, `/onair1` and `/onair2`. Leave "Shutdown source when not visible" and "Refresh browser when scene becomes active" unticked. To use them in several scenes, put them in one scene and add that scene to the others. For smooth animations, choose **60** under OBS's **Settings > Video > Common FPS Values** and leave "Use custom frame rate" unticked on these sources.
2. Choose **OBS** under **Settings > Broadcast program**, or on the last step of the setup page. That hides everything that only works with vMix, stops sending to vMix, and has home runs and strikeouts play in the scorebug. Choosing **vMix** brings it all back with its settings kept.

3. For ad breaks, make a scene called Ads with one **Browser** source in it, 1920 x 1080: `http://localhost:5000/ads`. Tick **Control audio via OBS**, and leave the same two boxes unticked. On **Game day > Ad breaks**, tick **Load each break by itself**.

OBS has no List, so the scoreboard plays the ads itself on that page. They start a second after the Ads scene goes on air, while the logo covers any stinger, and the logo comes back when they are done. Switch to your cameras yourself. An ad you cut away from starts again if you go back to the scene in the same break. The break countdown, what each ad counts for and the sponsor PDF are the same as with vMix. Videos have to be MP4 or MOV with H.264 video, and the page says which ones OBS can't play.

What only works with vMix: titles made in vMix that read the data sources, and noticing by itself when the stream starts.

## Social posts

**Social posts**, at the top of the Graphics page, makes pictures to post from the same game data, in the Barnstormers TV look:

- **YouTube thumbnail**, 1280 x 720
- **Live tonight**, **Starting lineup** and **Final score**, 1080 x 1350

Press **Save image** and post it yourself; nothing is sent anywhere. You can change each headline, where to watch, and the bottom line, and that computer remembers them. Starting lineup has either team. Until the game is over, the final score post shows the inning in place of its headline.

## Rundown

`http://localhost:5000/rundown` lines up the graphics for a show in sections, such as Pre-show and Post-show. Tap a preset or a blank template on the left to add it after the selected item, or drag it in. The selected item is previewed at the right, above what is on each screen now, and its choices are below the running order.

- In the **State** column, right-click an item to get it ready, then click it to put it on air. Or double-click it to put it straight on. On an iPad, double-tap it.
- **Outputs** shows exactly what each screen is doing, animations included. **Preview** plays the selected item before it goes on.
- **Take** puts the selected item on air, on the screen it is set to. **Next** and **Last** only move the selection. Tick **Move on after each take** to run a section with one button.
- An item follows its preset. Changing it in the rundown changes only that item, marked with a *, until **Go back to the preset** is pressed.
- **Live link / Manual**, above the selected item's settings, chooses where the graphic gets its words. **Live link** fills in from the CBL and the scoreboard. **Manual** starts with what live data says now and lets you type over every field, change the photos and logos, and pick the colours. A manual item says **Manual** in the running order and never changes by itself, so check it before the next game. The Graphics page has the same switch.
- **Rename** changes the selected item's name in the rundown. Clear it to go back to the preset's name.
- **Sections** holds the usual sections, kept from game to game. Add one to the rundown, save a section you have set up as a usual one, or start again with all of them.
- If an item can't be shown yet, its row says why, and taking it leaves whatever is on air alone.
- The rundown is kept from game to game. A new game goes back to the top.
- Drag an item to rearrange it, or drag a preset or template in from the left. A yellow line shows where it will land.
- Rest the mouse on a preset or template to see what it looks like. One that can't fill itself in yet shows an example.
- The page fits on one screen. Only the two lists scroll.
- On the keyboard, the up and down arrows move and Enter takes.

| Stream Deck address | Does |
| --- | --- |
| `/api/rundown/take` | Takes the selected item |
| `/api/rundown/next`, `/api/rundown/last` | Moves down or up one |
| `/api/slab/hide?screen=1` | Clears onair1 |
| `/api/slab/hide?screen=2` | Clears onair2 |

## Screens and Stream Deck

**Two graphics at once:** add `http://localhost:5000/onair2` as a second Web Browser input on another overlay, and tap the **2** beside one of the two on the On air tab of the Graphics page. It goes up on screen 2 from then on, from its Stream Deck and DashBoard buttons too, until you tap **1**. Whichever overlay is higher in vMix covers the other where they overlap.

**Ross DashBoard:** the Stream Deck tab of the Graphics page also makes a control panel for DashBoard, Ross Video's free program for Windows and Mac. Choose whether DashBoard runs on this PC or another computer, and touchscreen or mouse buttons, then open the downloaded file in DashBoard. Buttons for full-screen graphics are blue, and anything on air is red.

- The address of the scoreboard PC is at the top of the panel. Type another one and press Enter to change it. It turns green and says **Connected** when the scoreboard answers.
- Every graphic has a button that puts it on, and takes it off when pressed again. It is red while the graphic is on air. **Take**, **Next** and **Last** work the rundown, and the scorebug, both screens, **Break roll-out** and **Everything off now** have their own buttons.
- The score, what is on each screen and the time left in an ad break are along the top. If a graphic can't be shown, the reason comes up at the top right.
- **Ball**, **Strike**, **Foul**, **Out**, runs, errors and **Undo** are always near the top, with each team's in its own colour. They are locked when the panel opens, so nobody scores by accident: press **Unlock** to use them, and **Lock** when the iPad is doing it. They do what the iPad's buttons do, in the same game, so have one person score each play. **HR** scores a home run for the batter who is up, with everyone on base, and plays the animation. It only works for the team that is batting.
- The **In game** tab is for while the ball is in play: lower thirds and slabs in rows for the batter, the pitcher, the game and the CBL leaders, and nothing that fills the screen. Graphics for between innings, around the league and delays are under **More**.
- To show who is warming up, type a name or number in the **Warming up** box on the In game tab, press Enter, then press **Warming up**. It only shows the graphic, so it never matters if they don't come in. Press it again to take it off, or type someone else and press once to change it. With the box empty it uses whoever was chosen on the Graphics page.
- To make a pitching change, type a name or number in the **New pitcher** box on the In game tab, press Enter, then press **Pitching change**. It is locked with the scoring buttons. It finds the pitcher on the CBL roster, and says so if they aren't on it.
- Under the score is who is up, who is pitching and their pitch count, who is on base, and three lights: vMix or OBS, the iPad and the CBL's stats. Green is working, red has stopped answering, and dark hasn't been used since the scoreboard started.
- To change a typed graphic while it is on air, type the new words and press its button once.
- The **Pre-show** tab has the pre-game graphics in order and more to fill time. Type in the boxes at the bottom, press Enter, then press the button: **Player or #** goes with Player interview and Select a player, **Interviewer** with Player interview, **Anthem singer** with Anthem, and the words with **Full line**. An empty box leaves what was there before.
- The **Players** tab has both batting orders and pitchers, filled in from the lineups and changed by substitutions. Choose **Season stats**, **Today** or **Full screen** and a screen, then press a player. Press again to take them off.
- Above each button is a little picture of the kind of graphic it is, with made-up names, and above the rundown is the picture of the item that goes up next.
- The **Yours** tab has the graphics you saved yourself on the Graphics page, up to 24. It fills in by itself, so there is nothing to download again after adding, renaming or deleting one.

It uses the same port as the iPad, so another computer has to be on the same network. If DashBoard is on the same computer as the scoreboard, use `localhost` as the address: it never changes, whatever network the computer is on.

**Stream Deck:** add a Website action, paste an address from the Stream Deck tab of the Graphics page and tick "GET request in background".

| Address | Does |
| --- | --- |
| `/api/slab/toggle?preset=pitcher` | Shows whoever is on the mound, or hides them. Covers both starters and every pitching change |
| `/api/slab/toggle?preset=batter`, `batter-info`, `pitchers`, `due-up`, `pitching-change`, `player-of-the-game`, `lineup-away`, `lineup-home`, `matchup`, `series`, `crew`, `event` | The ready-made presets |
| `/api/slab/toggle?preset=<name>` | The same for any preset |
| `/api/player/toggle/home/3` | The third batter in the home order, whoever that is now. Use `away` or `home`, and 1 to 9 or `P` for the pitcher. Add `?as=today` for today's at-bats or pitching, `?as=full` for the full screen, and `&screen=2` for screen 2 |
| `/api/slab/show`, `/toggle` | Whatever is loaded on screen 1. Add `?screen=2` for screen 2 |
| `/api/slab/background` | Background video on or off behind whatever is loaded on screen 1. Add `?screen=2` for screen 2 |
| `/api/slab/hide` | Hides both screens. Add `?screen=1` or `?screen=2` for just one |

- The slab has room for three rows: the first three stats or lines of words picked, in order.
- Changing pitcher while the slab is up takes it out and brings the new one in. It never comes on by itself: it starts hidden, and hides if there is nobody to show or the scoreboard stops for 8 seconds.
- Each graphic has its own sponsor slot. With no logo the sponsor box is left off and the rest closes up.
- On the matchup graphics a team logo fills its circle: the longest side spans it and the circle cuts off the corners.
- A photo is used once its background has been removed. Until then, or when there isn't one, a grey outline of a person fills in. A player wipe only ever uses real photos.
- `slab.xml` still carries whatever is loaded on screen 1, for a vMix title. `slab.xml?screen=2` is the other one.
- A preset keeps the choices, not the numbers, so it always shows the latest stats.
- "Whoever is batting", "Whoever is pitching", "Home team" and "Away team" follow the game, and change on screen if the slab is up.
- Batters' season numbers include today. Pitchers' season and career numbers are coming into today.
- Sponsor logos are uploaded at the bottom of the page. Add a slot for each place a sponsor appears. New slots go on the end; deleting one moves the slots after it up a row in vMix.
- **Defensive alignment** comes with the Rawlings logo, the league's sponsor for it, and both defensive lineups use it. Change or remove it like any other. The picture is `league_sponsors/rawlings.png`.
- **Inning sponsor** is one row whose logo follows the inning: one each for 1 to 9, and one for extra innings. It changes when the scoreboard moves to the next full inning, and is blank for an inning with no logo. Any graphic can use it: choose **Current inning sponsor** under *Sponsor logo from*. If an inning has a sponsor and its bumper hasn't been up by the third out in the top half, the Game tab says so until you show or skip it. Only the Sponsor bumper set to Current inning sponsor counts, and it has to be up for 4 seconds. As the break before an inning ends, a box also comes up with **Show it** and **Not now**. When vMix is running the ads, it counts down the last 10 seconds. Otherwise it comes up when the longest break under *Game day*, less the ad read, has gone by since the third out or **Roll break**. It goes away at the first pitch. The 1st inning has no break before it, so it only gets the reminder.
- Presets are kept in `graphics.json` and event photos in `graphic_images/` on this PC. `graphics.html`, `social.html`, `gameday.html`, `onair.html`, `scorebug.html` and the `fonts`, `wordmarks` and `backgrounds` folders have to sit beside `index.html`.

## Schedule sheet

Paste a Google Sheets link under **Settings > Schedule sheet**. The sheet must be shared with "Anyone with the link". `schedule_template.csv` can be imported to start one.

| Date | Time | Opponent | Home/Away | Theme |
| --- | --- | --- | --- | --- |
| 2027-05-15 | 7:35 PM | Barrie Baycats | Home | Opening Night |

- Page 3 has five rows: `opponent`, `opponent_abbr`, `opponent_colour`, `opponent_logo`, `home_away` (`vs` or `@`), `game_date` (SUN. August 15th), `first_pitch`, `theme` and `game_colour` (red at home, gold away).
- Page 4 has one row: `headline`, `date_time`, `theme`, the same opponent columns, `team_logo`, `game_date` (Sunday, August 15th), `first_pitch` and `game_colour`.
- Today's game is not counted as a next game. The sheet is read every 5 minutes, and Settings lists any row that can't be read.

## Stats for the commentators

Open `http://<this PC's IP>:5000/stats` on their laptop, tablet or monitor. It updates every second, and nothing on it can change the game.

- Solid green is the batter at the plate. Pale green is on deck and in the hole. After the third out, the first three batters for the other team are pale green.
- Batters' season numbers include today. Pitchers' season numbers are coming into today.
- Click or tap a player for everything about them: today, this season, every season back to 2010, career, their last five games, how they've done against tonight's opponent this season, age, hometown, awards, and any milestone they are close to. For someone new to the team this season, **Joined** says when and how: in a trade, from another CBL team, or new to the CBL. It stops above the countdown, so a break is never covered.
- How to say a name is in gold beside it, from the CBL. To add or fix one, open the player and type it under **How to say it**. It is kept on this PC for every game. Save it blank to go back to the CBL's.
- While the ads play, the bottom of the page counts down the time left in the break, and turns red for the last 15 seconds. It follows the vMix List chosen under Ad breaks, or the ads page in OBS, whether or not the scoreboard fills it.
- The rest of the time, the space under the lineups shows the next break, how the runs scored, who is close to a milestone, the weather, season series and umpires, and the other CBL scores. As substitutes and relievers are added above, it shows fewer lines so the page still fits.
- Ad reads come up beside the countdown during the break before them, with the logo and the words, and stay until the first batter is done. An inning sponsor whose bumper hasn't run stays on the screen as a small reminder. Type the names and words, or add other reads, under **Game day > Ad reads**.

`stats.html` has to sit beside `index.html`.

## vMix data sources

Each is available as `.xml` or `.csv` at `http://<PC>:5000/api/...`

| Source | Contents |
| --- | --- |
| `currentbatter` | Whoever is at bat, either team. Replaces `homebatter` and `awaybatter`. |
| `gameinfo` | Teams, colours, logo/background/video paths, umpires, broadcasters, `first_pitch`, and the weather for the game: `hour1_`, `hour2_` and `hour3_` with `time`, `temp`, `wind` and `icon`, then `weather_credit` |
| `startinglineups` | XML only. Page 1 is the home team, page 2 the away team: ten `player` rows (the batting order, then the starting pitcher) with `player_name`, `player_number`, `player_position` and `player_headshot`. Add `?page=1` or `?page=2` for a single page. Keeps the starters after substitutions. |
| `dueup` | The next three batters, starting with whoever is up. Switches to the other team at the third out. Fields are `team`, colours and `logo`, then `batter1_`, `batter2_` and `batter3_` with `name`, `first_name`, `last_name`, `number`, `position`, `order`, `today`, `avg`, `hr`, `rbi` and `headshot`. |
| `startingpitchers` | XML only. Two rows, home then away; `?page=1` or `?page=2` for one. Replaces `homepitcher` and `awaypitcher`, which still work. Columns: `pitcher_name`, `first_name`, `last_name`, `pitcher_number`, `headshot`, `team`, `team_abbr`, `team_colour`, `team_colour_2`, `team_logo`; `season_` with `record`, `era`, `whip`, `ip`, `strikeouts`, `walks`, `games`, `starts`; `career_` with `record`, `era`, `ip`, `strikeouts`; `today_` with `ip`, `pitches`, `strikeouts`, `walks`, `hits`, `runs`. Season and career are coming into today. |
| `extrastats` | XML only, from the CBL about every 45 seconds. `?page=1` is around the league: today's games apart from this one, always six rows, with `away_team`, `away_abbr`, `away_colour`, `away_logo`, `away_score`, the same for `home_`, and `status` (7:05 PM, Top 5th, Final, Final/10, Postponed). `?page=2` is the standings: nine rows with `rank`, `team`, `abbr`, `colour`, `logo`, `wins`, `losses`, `record`, `pct`, `games_back`, `streak`, `last_10`, `home_record`, `away_record`, `run_diff` and `clinched` (`x`). `?page=3` is the next 5 games and `?page=4` the next home game, both from the schedule sheet below. `?page=5` is the sponsors: a row for each slot with `sponsor_slot` and `sponsor_logo` (a file on this PC). Without `?page` it gives all five |
| `slab` | The player or team graphic sent from the Graphics page. `type` (`player` or `team`), `header`, `name`, `first_name`, `last_name`, `position`, `number`, `headshot` (the logo for a team), `team`, `team_abbr`, `team_colour`, `team_colour_2`, `team_logo`, then for lines 1 to 3: `line_1` (the whole line), `line_1_title` (2027 Season, Career, Today) and `line_1_value_1`, `line_1_label_1` up to `_3`. All blank after Clear |
| `weather` | The city on the setup page, or your team's own, from Environment Canada. `now_`, `hour1_`, `hour2_` and `hour3_` with `temp`, `feels_like`, `condition`, `wind` and `icon`; `now_humidity`; the hours also have `time` and `rain_chance`. The hours are the one first pitch falls in (7 PM for 7:05) and the two after it; with no first pitch time in Game setup, the next three. Forecasts reach 24 hours ahead. Icons are the pictures in `weather_icons/`; swap in your own under the same file names. Then `forecast_line`, `alert` (blank if there is none), `updated` and `credit`. Checked every 10 minutes; the last forecast is kept if the internet drops. Show the credit with it. |
| `scoreboard`, `homerun`, `milestone`, `linescore` | Same as last year |

### Current batter fields

These follow the choices on the Game tab (This season, Last season, Career, Today, and which stats):

- `stat_title`: for example `This Season (12 Games)`
- `stat_headline_1` / `stat_1` through `stat_headline_4` / `stat_4`: the stat's name (`AVG`) and its number (`.267`), in the order you tapped them. Rows 5 and 6 are always blank.
- `single_line`: the same stats as one line of text
- `team_colour`, `team_colour_2`, `team_logo`: for whichever team is batting, from the **Teams** tab. Colours are written like `#c8102e`; the logo is a file on the broadcast PC, or the CBL's web address if you haven't uploaded one.
- `lt_bar`, `layout` (`full` or `single`), `stat_source`

`season_avg` and the other `season_*` fields always show this season, whatever is picked.

### Single line

Picking **Single line** or **Full** sends the vMix commands listed in Settings, one per line, top to bottom:

```
SetTextVisibleOff&Input=Lower Third&SelectedName=Stat2.Text
```

Put the matching `...On` commands under **Full** so the elements come back.

## Rosters

**More > Teams** shows each team's roster. **Edit** changes a player's number, position, how to say their name, bats, throws, height, weight, hometown, college and birthday, and whether they are on the team. What you type is used in place of the CBL's everywhere, and clearing a box goes back to the CBL's. **Add a player** is for someone the CBL hasn't listed. Numbers, positions and who is on the team start over each season. The rest is kept. A new number shows in tonight's lineup straight away, and two players with the same number are marked.

You don't have to type anything. The scoreboard starts from the roster the CBL set for each team this season, then follows every signing, release, trade and move to or from the inactive and injured lists, and looks again as the season goes on. Only active players are suggested for lineups, pitching changes and practice games.

Someone who isn't on the list yet can still play: add them on the Teams tab, or just type the name in full in the lineup. The pre-game check points out anyone who isn't on the CBL's active roster.

Jersey numbers come from the team's latest game this season, and before that from the CBL's list of players, which doesn't have everyone. A player who changed teams can still show the old number until the CBL updates it or you change it.

## Live player stats

Press **Find today's game** on Game setup once the CBL scorekeeper has opened the game. While connected you only score the pitches, and each player's daily line comes from the CBL:

1. Tap **Ball**, **Strike** and **Foul** as they happen. Ball four and strike three finish the at-bat by themselves.
2. When the ball is put in play, tap **In play, out** or **In play, safe**. That counts the pitch and brings up the next batter. Safe puts the batter on first; move the runners for anything more.
3. The batter's line is looked up after each at-bat and every 20 seconds, and appears once the CBL scorekeeper has entered it.

While the CBL keeps up, the Game tab only shows what you need: the count, the bases, **1B**, **2B**, **3B**, **HR**, **BB**, **K**, **HBP** and **DP**, and a set of graphics to put up with one tap. Tap one again to take it off. **Warming up** asks who it is, and never puts them in the game. Tap **Show every scoring button** to see the rest.

Every scoring button comes back by itself, with a message under them saying why, when:

- the CBL hasn't answered for a little over a minute, or
- the box score hasn't changed in 5 minutes while at least 4 batters finished on your iPad. A rain delay doesn't count, as nobody bats in one.

The graphics make room for them, and are still on the Graphics page. Score everything until the message goes away, then the page goes back to the short version.

With the iPad on its side, the whole tab fits on the screen without scrolling.

**Show scorebug** under the runner buttons is always there. It is red while the scorebug is up.

Balls, strikes, outs, runs, errors, base runners and your pitch count are never changed by the CBL. The result buttons always work:

- If you are ahead of the CBL, your entry stays until the CBL catches up. If the CBL scores the play differently, the player's line and the team's hits follow the CBL; runners stay where you put them.
- If the CBL posts a play before you press the button, press it as usual. It is only counted once.
- A player you edit by hand stays as you left them until you press **Use CBL stats**.
- **Use CBL for all** replaces every manual entry. Undo reverses it.
- Team hits come from the CBL too, unless you untick **Team hits (H) too**.

Relievers and substitutes need to be in your lineup before their stats can be filled in. The Live player stats panel names anyone who is missing.

## Seasons

"This season" follows the CBL's current season, and "Last season" is the one before it. To pin either, fill them in under Settings.

**Early in the season** there isn't much to show yet, so these use last season's numbers for a while. The season is always written on the graphic.

| Graphic | Uses last season until |
|---|---|
| Team comparison, and teams against the CBL average | Both teams have played 5 games, and they have met this season |
| One team against the CBL average, team leaders | That team has played 5 games |
| CBL leaders, stats leaders full screen | Teams have played 5 games on average |
| CBL standings | The first game of the season is over |
| Starting pitchers, and any pitcher against the CBL average | 5 innings each |
| A batter against the CBL average | 15 at-bats |
| Stats you picked yourself for a player or team | They have played |

A team or player with nothing from last season keeps this season's numbers. To always use one season, choose it under **Numbers from** on that graphic.

## Career stats

Career numbers are added up from the CBL's own stats, which go back to 2010 (there was no 2020 season). A name that comes back after nine years or more is taken as a different person, unless you say it is the same one (see below). To count seasons before 2010, upload your career totals once under **Settings > Career Stats**:

1. Choose the last season your totals include. CBL seasons after that are added on top, so nothing is counted twice.
2. Upload the CSV. Batting needs `Player`, `AB`, `H`, `HR`, `RBI` and `SB`, and also uses `G`, `R`, `2B`, `3B` and `Seasons`. Pitching needs `Player`, `IP`, `SO` and `ER`, and also uses `G`, `GS`, `W`, `L`, `BB`, `H` and `Seasons`.

Google Sheets are no longer used.

## New and returning players

**Game day > New players** lists a team's players with what there is to show for each, starting with those who have nothing. Choose one, or type a name that isn't listed, and add the team or league they came from, the year and up to four stats. It is kept for every game, in `other_leagues.json`, and never counts toward CBL career totals, records or milestones. The **New?** button beside each batter on the Lineup tab opens the same page.

The first time up, Automatic uses the first of these a player has:

1. This season, from 15 at-bats on (five innings for a pitcher)
2. Last season in the CBL
3. Their line from another league, if it is newer than their last CBL season
4. Their latest CBL season, however long ago, with its year on the graphic
5. Career
6. Height, weight and hometown, if they have not played this season either

2, 4 and 5 also need 15 at-bats or five innings. **Last season** finds the latest CBL season too. Older seasons have no OBP or walks, so those are left off.

If the CBL has someone of the same name from nine or more years ago, the page asks whether it is the same person. The pre-game check lists anyone in tonight's lineup with no stats at all, and any name to confirm.

## Tests

```
python -m pip install pytest
python -m pytest tests
```
