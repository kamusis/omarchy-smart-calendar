# Smart Calendar for Omarchy

A drop-in replacement for Omarchy's built-in clock & calendar panel (`omarchy.clock`) that brings your **Google Calendar / ICS agenda**, **AI-assisted venue resolution**, **embedded route map thumbnails**, **driving ETAs with leave-by suggestions**, and **automatic Omarchy departure reminders** directly into the top bar popup.

![Smart Calendar preview](preview.png)

## Features

- **Full `omarchy.clock` drop-in**: Keeps the year/life progress bars, ISO week numbers, keyboard navigation (`←`/`→`, `[`/`]`, `t`, `w`, `r`), and Omarchy's default `Super + Ctrl + Alt + D` calendar hotkey (`clonedFrom: "omarchy.clock"`).
- **Private ICS Calendar Sync**: Reads one or more HTTPS `.ics` feeds (Google Calendar private iCal address, Fastmail, Nextcloud, iCloud, etc.) with RRULE recurrence expansion, timezone normalization, and local caching.
- **Instant Opening (Background Pre-Computation)**: Travel lookups never block opening the panel. Whenever the calendar syncs in the background, upcoming events are enriched asynchronously and cached in `~/.cache/omarchy/calendar-travel.json`.
- **Smart Location & Venue Extraction**:
  - Works out of the box with deterministic address parsing + geocoding (GSI Japan / Nominatim) — **no AI provider is contacted unless you explicitly opt in**.
  - Optional **opt-in** (`"useAgent": true`) tool-free AI enrichment cleans noisy venue strings, extracts venues mentioned inside event titles when `location` is empty, and adds localized departure/parking notes using strictly tool-free inference (OpenAI-compatible HTTPS/loopback endpoint, `pi --no-tools`, or `claude --tools ""`).
  - Detects online meeting URLs (Zoom, Google Meet, Microsoft Teams, Webex, etc.) and displays a one-click **Join** pill instead of a driving route.
- **Embedded Route Map Thumbnails**:
  - Renders crisp local route preview PNGs (`pycairo` + GSI Pale in Japan / OpenStreetMap worldwide) showing primary & alternative routes, origin/destination markers, and a duration/distance pill.
  - Click the map or icons to jump straight into **Google Maps** or **Google Maps Driving Navigation** with origin and destination pre-filled.
- **Traffic-Aware Driving ETAs**:
  - Zero-key default via **OSRM** road-network routing + realistic urban traffic/parking buffer.
  - Optional **Google Routes API v2** (`TRAFFIC_AWARE`) when you provide your own `googleMapsApiKey` (automatically refreshes same-day traffic every 60 minutes).
- **Automatic Native Omarchy Departure Reminders**:
  - Automatically arms native `systemd-run --user` timers (compatible with `omarchy-reminder` and the top bar `omarchy.indicators` bell) **on the day of the event** so your reminder bell stays clean until the day you actually need to leave.
  - Future days show a subtle scheduled bell (`󰂜`) inside the calendar card, with a one-click toggle to mute or re-enable per event.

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
    "useAgent": false,
    "inferLocationFromTitle": true,
    "agentRunner": "auto",
    "agentModel": "",
    "agentEffort": "low",
    "llmEndpoint": "",
    "llmModel": "",
    "llmApiKey": "",
    "renderMap": true,
    "autoReminder": true,
    "reminderSameDayOnly": true,
    "googleMapsApiKey": ""
  },
  "calendars": [
    {
      "name": "Google",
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

## Dependencies

- **Required**:
  - Omarchy Shell (`quickshell`)
  - `python3` (standard library only for ICS sync, geocoding, and routing)
- **Optional (graceful fallback if absent)**:
  - `python-cairo` (`pycairo`) — for rendering local route map thumbnails
  - Tool-free AI backend (only used if you explicitly set `"useAgent": true`): either a direct OpenAI-compatible HTTP endpoint (`travel.llmEndpoint` + `travel.llmModel`), `pi` (`--no-tools --no-extensions --no-mcp --no-skills --no-context-files --no-prompt-templates --no-session`), or `claude` (`--tools "" --strict-mcp-config --setting-sources "" --no-session-persistence`)
  - `systemd-run` / `omarchy-reminder` — for automatic departure reminder timers

## Network, Background Tasks & Privacy Disclosure

- **External HTTPS endpoints contacted (only when configured/enabled)**:
  - Your configured HTTPS `.ics` calendar URLs (`fetch_events.py`, periodic refresh every `refreshMinutes`, disable by setting `"refreshMinutes": 0`).
  - Geocoding: `msearch.gsi.go.jp` (Japan addresses) and `nominatim.openstreetmap.org`.
  - Routing: `router.project-osrm.org` (default) or `routes.googleapis.com` (only if you supply `googleMapsApiKey`).
  - Map tiles (only when `renderMap` is `true` and `pycairo` is installed): `cyberjapandata.gsi.go.jp` (Japan) or `tile.openstreetmap.org` (worldwide), cached locally under `~/.cache/omarchy/travel-tiles/`.
  - Origin fallback (only if `origin` and Omarchy Weather location are both unset): `geo.omarchy.org`.
- **Opt-In Tool-Free AI Enrichment (OFF by default)**:
  - AI enrichment is **disabled by default** (`useAgent` defaults to `false`). No calendar data is sent to any AI model or CLI unless you explicitly set `"useAgent": true` in `~/.config/omarchy/calendar.json`.
  - **Data disclosed when opted in**: For upcoming events within `lookaheadDays` (excluding past events and online meeting URLs), the batch sends `date`, `time`, `allDay`, `title`, `location`, and your configured `origin` (address string + coordinates) to your chosen AI provider.
  - **Tool-free execution boundary**: Every supported AI path is strictly tool-free (pure HTTP Chat Completions without tools/functions, `pi` with all tools/extensions/MCP/skills/context files disabled, or `claude` with `--tools "" --strict-mcp-config --setting-sources ""`), executed in an empty temporary working directory so untrusted calendar text cannot trigger filesystem or shell actions. Runners without a hard tool-free switch are intentionally unsupported.
- **Reminders**: When `travel.autoReminder` is `true`, user-scoped `systemd-run --user` timers (`omarchy-reminder-0m-cal-*`) are managed in `$XDG_RUNTIME_DIR/omarchy-reminders`. Set `"autoReminder": false` to disable.
- **Local storage**: Secrets stay only in your `~/.config/omarchy/calendar.json` (mode `0600`); caches live under `~/.cache/omarchy/` (mode `0600`).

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
       ~/.cache/omarchy/travel-maps \
       ~/.cache/omarchy/travel-tiles
# Optional: remove your calendar configuration
# rm -f ~/.config/omarchy/calendar.json
```

## License

MIT License — see [LICENSE](LICENSE). Built on top of Omarchy's MIT-licensed `omarchy.clock` plugin.
