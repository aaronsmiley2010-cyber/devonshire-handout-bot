# handout

A Slack bot (display name: **handout**) that turns post-visit audio
recordings into branded client handouts from Dr. Aaron Smiley at
Devonshire Veterinary Clinic.

## How it works

1. In Slack, you upload an audio clip of an exam-room visit (or paste a
   `.txt` / `.docx` transcript) and **@mention the bot** in the same
   message or thread.
2. The bot pulls the auto-generated transcript from Slack, sends it to
   Claude, and drafts a structured handout (diagnosis, meds, home care,
   warning signs).
3. The bot DMs **you** the draft PDF with **Approve** / **Regenerate** /
   **Discard** buttons.
4. Click **Approve** → the same PDF is shared into the original Slack
   thread for staff to email or print.

The PDF design matches your existing client-handouts branding —
Devonshire masthead, "By Aaron Smiley, DVM, Devonshire Veterinary
Clinic" byline, charcoal-on-white with the red accent.

---

## Project layout

```
devonshire-handout-bot/
├── app.py                  # Flask app — Slack events + interactions
├── handout_renderer.py     # PDF renderer (Design A, hard-coded brand)
├── claude_client.py        # Anthropic API call (transcript → handout dict)
├── slack_helpers.py        # File fetch, transcript extraction, uploads
├── state.py                # In-memory draft store (transcript + file_id)
├── requirements.txt
├── Procfile
├── runtime.txt
├── .env.example
├── slack_app_manifest.yml
└── README.md
```

---

## One-time setup

### 1. Create the Slack app

1. Go to https://api.slack.com/apps → **Create New App** → **From an app manifest**.
2. Pick the Devonshire workspace.
3. Paste the contents of `slack_app_manifest.yml`. **Don't worry about
   the `BOT_BASE_URL` placeholder yet** — we'll fill it in after Heroku
   gives us the URL.
4. **Install to Workspace** (Settings → Install App) and approve the scopes.
5. From **OAuth & Permissions**, copy the **Bot User OAuth Token**
   (starts with `xoxb-`) — this is your `SLACK_BOT_TOKEN`.
6. From **Basic Information** → **App Credentials**, copy the
   **Signing Secret** — this is your `SLACK_SIGNING_SECRET`.

### 2. Get your Slack user ID

In Slack, click your avatar → **Profile** → ⋮ menu → **Copy member ID**.
Looks like `U01ABCDEFG`. This is `DR_SMILEY_SLACK_USER_ID` — drafts get
DM'd here.

### 3. Get an Anthropic API key

Visit https://console.anthropic.com → **API Keys** → create a key. This
is `ANTHROPIC_API_KEY`.

### 4. Deploy to Heroku

```bash
cd /Users/aaronsmiley/Devonshire/devonshire-handout-bot
git init
git add .
git commit -m "Initial bot"

heroku create devonshire-handout-bot
heroku config:set \
  SLACK_BOT_TOKEN=xoxb-... \
  SLACK_SIGNING_SECRET=... \
  DR_SMILEY_SLACK_USER_ID=U01ABCDEFG \
  ANTHROPIC_API_KEY=sk-ant-...

git push heroku main   # or `master` depending on your default branch
heroku ps:scale web=1
```

Heroku will give you a URL like
`https://devonshire-handout-bot-xxxxx.herokuapp.com`. Copy it.

### 5. Wire the URL back into Slack

Go back to your Slack app config and replace `BOT_BASE_URL` with the
Heroku URL in **two** places:

- **Event Subscriptions** → Request URL = `<heroku-url>/slack/events`
  (Slack will send a verification challenge — should turn green
  immediately if the bot is up.)
- **Interactivity & Shortcuts** → Request URL = `<heroku-url>/slack/interactions`

Reinstall the app if Slack prompts you.

### 6. Smoke test

Health check:
```bash
curl https://your-heroku-url/healthz
# {"status":"ok"}
```

In Slack, in any channel where the bot is invited:
1. Drop in a short audio clip (record one with the paperclip → audio
   clip button).
2. Wait for Slack to finish auto-transcribing (15–30 sec, you'll see
   a transcript appear under the clip).
3. Reply in the thread with `@handout` (the bot only needs to be mentioned —
   any text after is fine, e.g. `@handout please draft this`).
4. The bot should react with ✍️, then DM you the draft a few seconds later.
5. Click **Approve** → final PDF posts back to the channel thread.

---

## Local dev (optional)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in real values
export $(grep -v '^#' .env | xargs)
python app.py          # runs on :5000
```

Use `ngrok http 5000` to expose your local server, then point the
Slack request URLs at the ngrok URL during development.

---

## Operational notes

- **Drafts live in memory.** A draft sticks around for ~48 hours by
  default (`DraftStore(max_age_seconds=...)` in `state.py`). If the
  Heroku dyno restarts, in-flight drafts are lost — review them
  promptly. For a single-DVM clinic this is fine; if it's not, swap
  `state.py` for a Redis-backed store.
- **Slack auto-transcription** requires Pro/Business+/Enterprise.
  The bot will tell you if a transcript isn't available yet.
- **Drug doses** are deliberately *not* included in the handout body
  — the prompt tells Claude to leave dosing on the prescription
  label. The "Medications going home" section names the drug and what
  to watch for, not the milligrams.
- **The Claude model** defaults to `claude-sonnet-4-5-20250929`. You
  can override with the `ANTHROPIC_MODEL` env var if you want to test
  Opus or a newer release.

---

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Slack URL verification fails | Heroku hasn't booted yet — wait 30s and retry the verify button. |
| Bot reacts ✍️ but never DMs you | Check `heroku logs --tail` — usually a missing scope or wrong `DR_SMILEY_SLACK_USER_ID`. |
| "Transcript not available" | Slack hasn't finished transcribing the audio yet, or the workspace is on Free plan (no auto-transcription). |
| Buttons do nothing | Interactivity Request URL not set, or signing secret mismatch. |
| PDF renders but no images/icons | Expected — this design uses no images, just typography and color. |

---

## Why these choices

- **Heroku + Flask** over a managed Slack app: gives you full control
  over the prompt, the PDF design, and the data flow. ~$5–10/mo on
  Heroku Eco dynos.
- **Tool-use prompting** for Claude (vs. free-form JSON parsing):
  guarantees a well-formed handout dict every call. Fewer 2 AM bugs.
- **PDF in DM, share on approve** (vs. emailing the client directly):
  keeps the human-in-the-loop review step intact. The bot never sends
  anything to a client without your click.
