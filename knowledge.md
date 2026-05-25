# mcp-musescore — Knowledge Base

## Generating a report for an open score

**Prerequisites**
- MuseScore is open with the score loaded
- The MCP WebSocket plugin is running (Plugins → MuseScore API Server)

**One command:**
```bash
cd ~/repos/mcp-musescore
./generate-report.sh "Score Name" 80
```

- First argument: display name for the score (used in the HTML title and output folder name)
- Second argument: BPM for the live playhead clock (optional, defaults to 120)
- Omit both arguments to be prompted interactively
- The script auto-opens the generated HTML in your browser on macOS

**Output location:**
```
output/<slug>/analysis-report.html
```
where `<slug>` is the score name lowercased with spaces replaced by dashes.

---

## Live playback tracking in the HTML report

The HTML report connects to MuseScore over WebSocket (`ws://localhost:8765`).

**How position tracking works:**
- The QML plugin broadcasts `{"type":"playPosition", measure, tick, beat}` push messages to all connected browser tabs every **150 ms** while playback is running
- The plugin also pushes on every **score selection change** (`onScoreStateChanged`), which fires when MuseScore moves the playback cursor between notes
- MuseScore 3 does not expose the real playback tick to plugins, so position is estimated from BPM × elapsed time; if MS3 moves the selection during playback the real tick is used instead
- The HTML poll (every 400 ms) is a fallback and also refreshes the **Selected Notes** panel

**Panels updated during live playback:**
- Piano roll playhead
- Current Playing Measure (notes + Circle of Fifths)
- Selected Notes (Circle of Fifths + chord estimate)

---

## Restarting after plugin changes

The QML plugin (`musescore-mcp-websocket.qml`) must be reloaded for changes to take effect:
1. Quit MuseScore completely
2. Reopen MuseScore and load the score
3. Run the plugin (Plugins → MuseScore API Server)
4. Refresh the HTML report in the browser

HTML-only changes (regenerated via `generate-report.sh`) take effect with a browser refresh only — no MuseScore restart needed.

---

## Asking Claude to generate a report

While in a Claude Code session, just say:

> "Generate a report for [score name] at [BPM] BPM"

Claude will run `generate-report.sh` (or the underlying Python script directly) against the currently open score.

---

## Key files

| File | Purpose |
|------|---------|
| `generate-report.sh` | One-command report generation |
| `analyze_musescore_score.py` | Report generator — fetches score via WebSocket, produces HTML + JSON |
| `musescore-mcp-websocket.qml` | MuseScore plugin — WebSocket server on port 8765, push broadcast |
| `output/<slug>/analysis-report.html` | Generated live report |
| `output/<slug>/score.json` | Raw score data from MuseScore |
