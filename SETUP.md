# Jarvis setup runbook

Every step here needs you personally — credentials, OS permissions, QR scans.
Nothing in this list can be done for you remotely. Do them in any order; Jarvis
starts with whatever is ready and skips the rest.

Run `python3 doctor.py` after each one to confirm.

---

## 0. Base install

```bash
cd ~/Documents/personal-agent
./install.sh            # add --with-python if it says you need Python
```

You also need to be logged into Claude Code on this Mac (run `claude` once and
sign in), or have `ANTHROPIC_API_KEY` set in `.env`.

**Make it yours: `config/owner.json`.** The installer creates it from
`config/owner.example.json`. Fill in:

| field | what |
|---|---|
| `name`, `full_name` | what Jarvis calls you, and the name it uses on phone calls |
| `imessage` | where Jarvis texts you - your Apple ID email or phone, the one your self-chat uses |
| `phone` | your cell (`+1...`), for wake-up calls and "find my phone" |
| `timezone` | e.g. `UTC` |
| `home` | a label plus lat/lon (right-click your house in Google Maps to copy them) - weather, gas prices, alerts |
| `school` | optional - short name, full name, lat/lon; leave `short` empty if you're not a student |
| `partner` | optional - first name, used by the date planner |
| `area_code` | for the Jarvis phone number, if you set one up |

Once `./jarvis` works, `./install.sh --enable-jobs` turns on the always-on
features (the iMessage watcher, morning briefing, email scan and the rest).
Text yourself once in Messages first - the watcher listens to your self-chat.

---

## 1. iMessage + SMS — 2 minutes, biggest payoff

**Full Disk Access.** Terminal cannot read `chat.db` without it.

1. System Settings → Privacy & Security → Full Disk Access
2. `+`, add **Terminal** (or iTerm, or whatever you launch Jarvis from)
3. Quit and reopen Terminal completely — the permission only applies to a fresh process

Verify: `python3 doctor.py` should report a message count.

**Sending.** The first send pops a one-time "Terminal wants to control
Messages" dialog. Allow it. If you miss it: System Settings → Privacy &
Security → Automation → Terminal → enable Messages.

**SMS too:** on your iPhone, Settings → Messages → Text Message Forwarding →
enable this Mac. Green-bubble texts then land in the same database.

---

## 2. Google (Gmail + Calendar) — 10 minutes

1. https://console.cloud.google.com → new project
2. APIs & Services → Library → enable **Gmail API** and **Google Calendar API**
3. OAuth consent screen → External → add yourself as a test user
4. Credentials → Create credentials → OAuth client ID → **Desktop app**
5. Download the JSON, save it as `config/google_client_secret.json`

First run opens a browser once and writes `config/google_token.json`. It
refreshes itself after that.

Note: as an unverified app your token expires every 7 days while the consent
screen is in Testing. Publishing the app (same screen) removes that.

---

## 3. Telegram — 5 minutes, fully legitimate

1. https://my.telegram.org → API development tools → create an app
2. Put `api_id` and `api_hash` into `.env`
3. `python3 auth_telegram.py` — enter the code Telegram sends you

Telegram supports third-party clients by design. No ban risk. You get full
history and search.

---

## 4. Slack — 5 minutes

1. https://api.slack.com/apps → Create New App → From scratch
2. OAuth & Permissions → **User Token Scopes** (not Bot scopes):
   `channels:history`, `channels:read`, `groups:history`, `groups:read`,
   `im:history`, `im:read`, `mpim:history`, `mpim:read`, `search:read`,
   `chat:write`
3. Install to Workspace → copy the **User OAuth Token** (`xoxp-...`)
4. `SLACK_USER_TOKEN=xoxp-...` in `.env`

It must be the user token. A bot token cannot see your DMs.

---

## 5. Signal — 10 minutes

```bash
brew install signal-cli     # install Homebrew first if `brew` is missing
signal-cli link -n "jarvis"
```

That prints a `sgnl://` URI. Turn it into a QR (`brew install qrencode` then
`qrencode -t ANSI "sgnl://..."`) and scan it in Signal → Settings → Linked
Devices. Put your number in `SIGNAL_PHONE`.

**Limitation worth knowing:** Signal keeps no history on its servers. A newly
linked device sees messages from the moment it links, never before. Jarvis
stores what it pulls in `logs/signal_messages.jsonl`, so run `receive`
periodically if you want a searchable record.

---

## 6. WhatsApp — 5 minutes, and read this first

WhatsApp has **no official API for personal accounts**. The Business API is a
different product: it only handles conversations with customers who message a
business number, not your own chats.

The bridge here uses Baileys, an unofficial reimplementation of WhatsApp's
multi-device protocol. It links as a companion device like WhatsApp Web.

**The risk is real.** Unofficial clients violate WhatsApp's terms, and Meta can
ban the number. Bans concentrate on bulk or automated-looking sending, and
read-only use attracts far less attention than blasting messages — but "less
likely" is not "safe." If losing that number would be a genuine problem, use
this read-only, or don't link it.

```bash
cd bridges/whatsapp
npm install
WHATSAPP_BRIDGE_TOKEN=pick-a-random-string npm start
```

Scan the QR in WhatsApp → Settings → Linked Devices. Put the same token in
`.env`. Leave the bridge running in its own terminal; it only captures
messages that arrive while it is up.

---

## 7. Instagram — read before asking why it doesn't work

**Personal Instagram DMs cannot be accessed programmatically. There is no API,
and this is not a configuration problem.**

Meta's Instagram Messaging API requires all of:
- a Business or Creator (Professional) account
- a Facebook Page linked to it
- an approved Meta app with `instagram_business_manage_messages`

and even then it only exposes conversations with that business account, with a
24-hour window for replies. It is a customer-service API, not a DM client.

Two things that actually work:

**A. Professional account (live, partial).** If you convert one of your
accounts — the detailing business is a plausible candidate — you get real API
access to *that* account's DMs. Set `IG_ACCESS_TOKEN` and
`IG_BUSINESS_ACCOUNT_ID`.

**B. Data export (history, complete).** Instagram → Settings → Accounts Center
→ Your information and permissions → Download your information → **JSON**.
Arrives by email in a few hours to a day. Unzip it and point
`IG_DYI_EXPORT_DIR` at the folder. You get your entire DM history, searchable.
It is a snapshot, so re-export when you want it current.

**Deliberately not built: `instagrapi` or any library that logs in with your
password and imitates the app.** It violates Meta's terms and Meta detects it
aggressively — checkpoint locks and permanent disables are the normal outcome,
not the rare one. Losing the MSA and business accounts to save a few API calls
is a bad trade. If you want it anyway, that is your call to make knowingly, but
I'm not putting it in the repo as if it were a supported path.

Run `capability_check` in Jarvis any time to see which paths are live.

---

## 8. Contacts

```bash
cp config/contacts.example.json config/contacts.json
```

Add people with their handles per platform. This is what makes "text Jordan"
resolve to a phone number instead of a guess. You can also add them from
inside Jarvis: *"add Jordan to contacts, his number is +1..."*

---

## Keeping it running

Jarvis is command-driven, so there is nothing to daemonize. Open a terminal,
run it, use it, close it. The only thing worth leaving running is the WhatsApp
bridge, since it can only capture messages while it is up.
