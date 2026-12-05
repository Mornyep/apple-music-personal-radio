# cover_lab (prototype)

An offline prototype of scene covers: it paints a cover plan from
`applemusic_mcp.radio.cover_plan` (scene, light, weather, sun/moon, seasonal
overlays) as landscapes in which every song of an edition becomes a hill, house or
building. It is not used by the radio; the live covers come from
`src/applemusic_mcp/radio/cover.py`.

- `landmarks.py` is the renderer and the demo driver.
- `draw.py` holds the Quartz/AppKit drawing helpers, the edition loader and the
  contact sheet that `landmarks.py` uses.

## Run

macOS only (Quartz/AppKit via PyObjC, installed with the project), after the radio
has made at least one edition:

```bash
.venv/bin/python experiments/cover_lab/landmarks.py OUT_DIR EDITION_ID [EDITION_ID ...]
```

It writes one preview and one final PNG per edition, `plan-sheet.png` and
`plans.json` into `OUT_DIR`. It touches no app and uploads nothing, but note:

- it copies the whole radio database into `OUT_DIR/radio-copy.sqlite3` (read-only
  backup of the live file), so the output folder holds your listening history;
  do not commit or share it;
- it asks Open-Meteo for the hourly weather of each edition's day (coordinates only).

`--force-date=EDITION_ID:YYYY-MM-DD:THEME` adds a demo row that paints a real
edition's songs on another date, to preview seasonal overlays.
