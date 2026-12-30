# Crew Comms

A phone-based party line for broadcast crew. People open a link, type a name and
passcode, and talk. No app install and no accounts for the crew.

- One party line that everyone hears
- Push to talk (hold the button, or the space bar on a laptop) or open mic
- Crew list showing who is on, muted or talking
- Everyone joins muted; reconnects by itself if the signal drops

It is separate from the Hollyland Solidcom: the two groups cannot hear each other
unless a laptop is bridged between them.

## Setup

You need [Node.js](https://nodejs.org) 22.9 or newer and a [LiveKit Cloud](https://cloud.livekit.io)
project, which carries the audio. Check their current free-tier limits against your
crew size and show length.

1. Create a LiveKit project and copy its URL, API key and API secret.
2. `cp .env.example .env`, then fill in those three values and a `CREW_PASSCODE`.
3. `npm install`, then `npm start`, and open http://localhost:3000.

## Putting it online for phones

Phones only allow microphone access on **https** pages, so opening your computer's
`http://192.168.x.x` address on a phone will not work. Host it on any service that
runs Node and gives you an https address (Render, Railway, Fly.io...):

- Build command: `npm ci`
- Start command: `npm start`
- Settings: the four values from `.env`, plus `TRUST_PROXY=1`

Never commit `.env`. Pick a hosting plan that does not go to sleep, or open the page
a few minutes before the crew arrives.

## Show-night tips

- Use earbuds. Speakerphone causes echo.
- Keep the page on screen. Locking the phone, switching apps or taking a call can cut the audio.
- Bring chargers, since the screen stays on.
- Try it at the venue first, on the network you will really use.
- Keep the director, TD and camera operators on the hardware headsets.
- Changing the passcode stops new joins. It does not remove people already on the line.

## Tests

`npm test` checks passcodes, permissions and file serving.
