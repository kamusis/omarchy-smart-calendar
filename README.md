# Smart Calendar for Omarchy

A drop-in replacement for Omarchy's built-in clock & calendar panel (`omarchy.clock`) that brings your **Google Calendar / ICS agenda**, **AI-assisted venue resolution**, **embedded route map thumbnails**, **driving ETAs with leave-by suggestions**, and **automatic Omarchy departure reminders** directly into the top bar popup.

![Smart Calendar preview](preview.png)

> *Month view with top-bar departure countdown pill (`Leave 21:36 (45m) +1`), theme-adaptive pastel count chips, all-day pills, one-click meeting Join, and an embedded Tokyo route map thumbnail.*

### Views & In-Panel Settings

| Upcoming 14-Day Agenda (`u`) | In-Panel Settings (`s` / `⚙`) |
| :---: | :---: |
| ![Upcoming 14-day agenda view](docs/upcoming-view.png) | ![In-panel settings view](docs/settings-view.png) |

## Features

- **Full `omarchy.clock` drop-in**: Keeps the year/life progress bars, ISO week numbers, keyboard navigation (`←`/`→`, `[`/`]`, `t`, `w`, `r`, plus `u` for Upcoming, `s` for Settings, `j` to Join meeting), and Omarchy's default `Super + Ctrl + Alt + D` calendar hotkey (`clonedFrom: "omarchy.clock"`).
- **Theme-Adaptive Pastel UI**:
  - Month grid shows **per-calendar pastel count chips** (`1`, `2`, `+N`) with day-cell hover previews and a rounded accent pill for Today.
  - All-day events render as slim pastel pills; timed events render as color-coded cards with **`NOW`** ongoing highlights and subtle past-event dimming.
  - Optional per-calendar `"color": "#RRGGBB"` in `calendar.json` (auto-assigned from a theme-friendly pastel palette when omitted).
- **Top-Bar Next-Event & Departure Countdown Pill**:
  - Shows your next physical departure (`󰄋 Dinner · Leave 17:40 (15m)`), upcoming meeting (`󰃭 Review · in 12m`), or ongoing event (`· until 12:00`) right beside the clock, with hover agenda preview and configurable lookahead (`30m` / `1h` / `3h` / `Today`).
- **`MONTH` / `UPCOMING` Views & In-Panel Settings (`⚙`)**:
  - Switch between the classic **Month** grid and a **Next 14 Days (`UPCOMING`)** grouped agenda with quick Join/Directions buttons and click-to-jump navigation.
  - Native in-panel **Settings (`⚙`)** to toggle bar pill, lookahead window, route map thumbnails, per-calendar visibility (`hiddenCalendars`), and inspect live integration status (origin, routing, disclosed AI destination, WeCom sync) — persisted in Omarchy `shell.json` without overwriting `calendar.json`.
- **Private ICS Calendar Sync**: Reads one or more HTTPS `.ics` feeds (Google Calendar private iCal address, Fastmail, Nextcloud, iCloud, etc.) with RRULE recurrence expansion, timezone normalization, online meeting link extraction (Zoom, Google Meet, Teams, Webex, Tencent Meeting, Feishu, DingTalk), and local caching.
- **Instant Opening (Background Pre-Computation)**: Travel lookups never block opening the panel. Whenever the calendar syncs in the background, upcoming events are enriched asynchronously and cached in `~/.cache/omarchy/calendar-travel.json`.
- **Smart Location & Venue Extraction**:
  - Works out of the box with deterministic address parsing + geocoding (GSI Japan / Nominatim) — **no AI provider is contacted unless you explicitly opt in**.
  - Optional **opt-in** (`travel.aiEnrichment.enabled: true` with an explicit `provider`) tool-free AI enrichment cleans noisy venue strings, extracts venues mentioned inside event titles when `location` is empty, and adds localized departure/parking notes using strictly tool-free inference (`"http"` OpenAI-compatible HTTPS/loopback endpoint, `"pi"` with `--no-tools`, or `"claude"` with `--tools ""`, passing private prompt text over `stdin` only).
  - Detects online meeting URLs (Zoom, Google Meet, Microsoft Teams, Webex, Tencent Meeting / `wemeet://` meeting codes, Feishu, DingTalk) and displays a one-click **Join** pill instead of a driving route.
- **Embedded Route Map Thumbnails**:
  - Renders crisp local route preview PNGs (`pycairo` + GSI Pale in Japan / OpenStreetMap worldwide) showing primary & alternative routes, origin/destination markers, and a duration/distance pill.
  - Click the map or icons to jump straight into **Google Maps** or **Google Maps Driving Navigation** with origin and destination pre-filled.
- **Traffic-Aware Driving ETAs**:
  - Zero-key default via **OSRM** road-network routing + realistic urban traffic/parking buffer.
  - Optional **Google Routes API v2** (`TRAFFIC_AWARE`) when you provide your own `googleMapsApiKey` (automatically refreshes same-day traffic every 60 minutes).
- **Automatic Native Omarchy Departure & Meeting Reminders**:
  - Automatically arms native `systemd-run --user` timers (compatible with `omarchy-reminder` and the top bar `omarchy.indicators` bell) **on the day of the event** for both physical departure times and online meetings (`meetingReminderMinutes`, default `10` min before start; `0` to disable).
  - Future days show a subtle scheduled bell (`󰂜`) inside the calendar card, with a one-click toggle to mute or re-enable per event.
- **Optional WeCom (`wecom-cli`) → Google Calendar One-Way Sync** *(disabled by default)*:
  - Opt-in integration for Enterprise WeChat (企业微信) users: periodically mirrors upcoming WeCom meetings and calendar schedules one-way into Google Calendar with full idempotency (creates new items, patches modified items in place via private `extendedProperties`, and deletes managed items removed in WeCom within the sync window).
  - Never touches your manually created Google Calendar events (and automatically skips creating duplicates when a similar manual event already exists at the same time).
  - Silently skips with zero UI errors when `wecom-cli` is not installed, not authorized, or Google OAuth has not been configured.

## Installation

```bash
omarchy plugin add https://github.com/kamusis/omarchy-smart-calendar.git --enable
```

To replace the built-in clock in the center of your bar:

```bash
omarchy bar remove omarchy.clock
omarchy bar put io.github.kamusis.smart-calendar --section center
```

> **Note:** After the first installation, restart the shell once (`omarchy-restart-shell`) if the popup shows a cached component from a previous clock widget.

## Keyboard Shortcuts

| Key | Action |
|---|---|
| `Super + Ctrl + Alt + D` | Toggle Smart Calendar popup (Omarchy default calendar hotkey) |
| `←` / `→` or `[` / `]` | Previous / next month |
| `{` / `}` | Previous / next year |
| `t` | Jump back to Today (Month view) |
| `u` | Toggle **Upcoming (Next 14 Days)** view |
| `s` | Toggle **In-Panel Settings (`⚙`)** |
| `j` | Join the next online meeting directly |
| `w` | Toggle week start (Sunday / Monday) |
| `r` | Trigger immediate calendar sync |
| `Esc` | Return to Month view (or close popup) |

## Configuration

Copy [`calendar.example.json`](calendar.example.json) to `~/.config/omarchy/calendar.json` (recommended permissions `chmod 600 ~/.config/omarchy/calendar.json`):

```json
{
  "refreshMinutes": 15,
  "origin": "Your Home or Office Address",
  "travel": {
    "enabled": true,
    "lookaheadDays": 14,
    "bufferMinutes": 15,
    "aiEnrichment": {
      "enabled": false,
      "provider": "",
      "model": "",
      "effort": "low",
      "endpoint": "",
      "apiKey": "",
      "inferLocationFromTitle": true
    },
    "renderMap": true,
    "autoReminder": true,
    "reminderSameDayOnly": true,
    "meetingReminderMinutes": 10,
    "googleMapsApiKey": ""
  },
  "wecomSync": {
    "enabled": false,
    "syncIntervalMinutes": 30,
    "lookaheadDays": 14,
    "googleCalendarId": "primary",
    "googleOAuthClientFile": "~/.config/omarchy/google-oauth-client.json",
    "googleTokenFile": "~/.config/omarchy/wecom-gcal-token.json",
    "includeMeetingRoomsInLocation": false,
    "includeMeetingCode": false,
    "titlePrefix": "",
    "syncMeetings": true,
    "syncSchedules": true,
    "skipExistingSimilarEvents": true
  },
  "calendars": [
    {
      "name": "Google",
      "color": "#7eb6ff",
      "url": "https://calendar.google.com/calendar/ical/YOUR_CALENDAR_ID/private-YOUR_SECRET_TOKEN/basic.ics"
    }
  ]
}
```

### Origin Resolution Order

1. `origin` (and optional `originCoords: { "lat": ..., "lon": ... }`) in `~/.config/omarchy/calendar.json`
2. Pinned city from Omarchy Weather (`~/.local/state/omarchy/settings/weather.json`, set via `omarchy-weather-location --set ...`)
3. IP geolocation fallback (`https://geo.omarchy.org/`)

### Optional: Google Routes API (Live Traffic)

To upgrade from free OSRM routing to Google's traffic-aware predictions:

1. Enable **Routes API** (`routes.googleapis.com`) in Google Cloud Console.
2. Create an API key restricted exclusively to `routes.googleapis.com`.
3. Add it to `travel.googleMapsApiKey` in `~/.config/omarchy/calendar.json` (or set `GOOGLE_MAPS_API_KEY` in your environment).

### Optional: WeCom (`wecom-cli`) → Google Calendar Sync

Disabled by default (`wecomSync.enabled: false`). To enable periodic one-way mirroring from Enterprise WeChat (`wecom-cli`) into your Google Calendar:

1. Install and authorize [`wecom-cli`](https://developer.work.weixin.qq.com/) (`wecom-cli auth show --status` should report `authorized`).
2. In Google Cloud Console, enable **Google Calendar API**, create a **Desktop App** OAuth 2.0 Client, and save the downloaded JSON to `~/.config/omarchy/google-oauth-client.json` (`chmod 600`).
3. Run the built-in browser OAuth flow once (uses least-privilege `calendar.events` scope and stores the token in `~/.config/omarchy/wecom-gcal-token.json` with mode `0600`):
   ```bash
   python3 ~/.config/omarchy/plugins/io.github.kamusis.smart-calendar/sync_wecom.py --auth
   ```
4. Preview the diff with `--dry-run`, then set `"wecomSync": { "enabled": true }` in `~/.config/omarchy/calendar.json`:
   ```bash
   python3 ~/.config/omarchy/plugins/io.github.kamusis.smart-calendar/sync_wecom.py --status
   python3 ~/.config/omarchy/plugins/io.github.kamusis.smart-calendar/sync_wecom.py --dry-run
   ```
   - `lookaheadDays` is clamped to `1–28` days (staying safely within WeCom's 30-day calendar query limit).
   - Events are created with `sendUpdates=none` and no guest email addresses (attendees and meeting rooms are written into the description), so coworkers are never emailed and remote office rooms will not trigger home driving-route lookups.
   - If `wecom-cli` is uninstalled, logged out, or returns an API error, the sync aborts/skips silently without deleting anything or showing errors in the panel.

## Dependencies

- **Required**:
  - Omarchy Shell (`quickshell`)
  - `python3` (standard library only for ICS sync, geocoding, and routing)
- **Optional (graceful fallback if absent)**:
  - `python-cairo` (`pycairo`) — for rendering local route map thumbnails
  - Tool-free AI backend (only used if you explicitly opt in via `travel.aiEnrichment.enabled: true` and choose a `provider`): `"http"` (OpenAI-compatible HTTPS/loopback `endpoint` + `model`), `"pi"` (`--no-tools --no-extensions --no-mcp --no-skills --no-context-files --no-prompt-templates --no-session`), or `"claude"` (`--tools "" --strict-mcp-config --setting-sources "" --no-session-persistence`). CLI prompts are passed over `stdin` rather than process arguments.
  - `systemd-run` / `omarchy-reminder` — for automatic departure reminder timers
  - `wecom-cli` — only if you opt in to `wecomSync.enabled: true` (silently skipped if absent or unauthorized)

## Network, Background Tasks & Privacy Disclosure

- **External HTTPS endpoints contacted (only when configured/enabled)**:
  - Your configured HTTPS `.ics` calendar URLs (`fetch_events.py`, periodic refresh every `refreshMinutes`, disable by setting `"refreshMinutes": 0`; HTTPS-only redirect guard). Local ICS parsing also scans `DESCRIPTION` and `X-GOOGLE-CONFERENCE` solely to extract allowlisted online meeting links or 9–11 digit Tencent/WeCom meeting codes (`wemeet://page/inmeeting?meeting_code=<digits>`); full event descriptions are never stored in cache and never sent to any AI provider.
  - Geocoding: `msearch.gsi.go.jp` (Japan addresses) and `nominatim.openstreetmap.org`.
  - Routing: `router.project-osrm.org` (default) or `routes.googleapis.com` (only if you supply `googleMapsApiKey`, HTTP redirects disabled).
  - Map tiles (only when `renderMap` is `true` and `pycairo` is installed): `cyberjapandata.gsi.go.jp` (Japan) or `tile.openstreetmap.org` (worldwide), cached locally under `~/.cache/omarchy/travel-tiles/`.
  - Origin fallback (only if `origin` and Omarchy Weather location are both unset): `geo.omarchy.org`.
  - WeCom one-way sync (OFF by default; only when `wecomSync.enabled` is `true` and both `wecom-cli` and Google OAuth are authorized): validates that `wecom-cli` resolves to a non-group/world-writable `wecom-cli` binary, runs read-only `calendar schedules list` / `meeting list` / `meeting get`, and syncs `subject`, start/end times, `meeting_room`, `creator_name`, `attendees[].name`, and cleaned `description` (join codes stripped unless you explicitly opt in via `includeMeetingCode: true`) to Google Calendar API v3 (`accounts.google.com`, `oauth2.googleapis.com`, `www.googleapis.com/calendar/v3`, strict host allowlist, HTTP redirects disabled, scope `calendar.events`, `sendUpdates=none`).
- **External protocol launch**: Clicking an event action opens either a validated `https://` URL or, for events containing a 9–11 digit Tencent/WeCom meeting code, a strictly allowlisted `wemeet://page/inmeeting?meeting_code=<digits>` URI via `xdg-open`.
- **Opt-In Tool-Free AI Enrichment (OFF by default)**:
  - AI enrichment is **disabled by default** (`travel.aiEnrichment.enabled` defaults to `false`, and `provider` defaults to `""`). Legacy `travel.useAgent` and implicit `agentRunner: "auto"` keys from earlier example configs are **ignored** — existing installations must explicitly renew consent using `travel.aiEnrichment` and pick a concrete `provider` before any calendar data is sent to an AI backend.
  - **Selected destination disclosure**: You explicitly choose the destination via `travel.aiEnrichment.provider` (there is no automatic CLI probing):
    - `"http"` → sends only to the HTTPS or loopback `travel.aiEnrichment.endpoint` URL you configure (with `travel.aiEnrichment.model`).
    - `"pi"` → sends to the provider/model configured in your local `pi` setup (or `travel.aiEnrichment.model`).
    - `"claude"` → sends to Anthropic's API via the local `claude` CLI (or `travel.aiEnrichment.model`).
    - The active destination is also recorded as `aiDestination` in `~/.cache/omarchy/calendar-travel.json` and displayed in the event's travel tooltip whenever AI enrichment was used.
  - **Data disclosed when opted in**: For upcoming events within `lookaheadDays` (excluding past events and online meeting URLs), the batch sends `date`, `time`, `allDay`, `title`, `location`, and your configured `origin` (address string + coordinates) to your selected destination.
  - **Tool-free & stdin-only execution boundary**: Every supported AI path is strictly tool-free (pure HTTP Chat Completions without tools/functions, `pi` with all tools/extensions/MCP/skills/context files disabled, or `claude` with `--tools "" --strict-mcp-config --setting-sources ""`), executed in an empty temporary working directory. For CLI runners (`pi` and `claude`), private prompt data (event titles, locations, and user origin) is passed exclusively via standard input (`stdin`), never in process arguments (`argv`). Runners without a hard tool-free switch are intentionally unsupported.
- **Reminders**: When `travel.autoReminder` is `true`, user-scoped `systemd-run --user` timers (`omarchy-reminder-0m-cal-*`) are managed in `$XDG_RUNTIME_DIR/omarchy-reminders` for both physical departure times and online meetings (`travel.meetingReminderMinutes`, default `10`, set `0` to disable). Reminder text is read from `0600` runtime files rather than passed in process arguments. Set `"autoReminder": false` to disable.
- **Local storage**: Secrets stay only in your `~/.config/omarchy/calendar.json` (mode `0600`) and optional OAuth files (`google-oauth-client.json`, `wecom-gcal-token.json` — token file stores OAuth tokens only without duplicating `client_secret`, written atomically with `O_EXCL|O_NOFOLLOW` and mode `0600`); UI preferences (`hiddenCalendars`, bar pill, lookahead, route maps toggle) are stored in Omarchy `shell.json`; caches live under `~/.cache/omarchy/` (mode `0600`).

## Removal

```bash
omarchy bar remove io.github.kamusis.smart-calendar
omarchy bar put omarchy.clock --section center
omarchy plugin remove io.github.kamusis.smart-calendar
```

To also remove cached data and configuration:

```bash
rm -rf ~/.cache/omarchy/calendar-events.json \
       ~/.cache/omarchy/calendar-travel.json \
       ~/.cache/omarchy/calendar-travel.lock \
       ~/.cache/omarchy/calendar-reminder-prefs.json \
       ~/.cache/omarchy/calendar-wecom-sync.json \
       ~/.cache/omarchy/calendar-wecom-sync.lock \
       ~/.cache/omarchy/travel-maps \
       ~/.cache/omarchy/travel-tiles
# Optional: remove your calendar configuration and OAuth tokens
# rm -f ~/.config/omarchy/calendar.json ~/.config/omarchy/wecom-gcal-token.json
```

## License

MIT License — see [LICENSE](LICENSE). Built on top of Omarchy's MIT-licensed `omarchy.clock` plugin.
