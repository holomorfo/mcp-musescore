# MuseScore MCP Workflow Notes

This file explains how the local MuseScore MCP setup works, where the code
lives, how to reload it, and how to run the analysis/annotation demo.

## Mental Model

MCP is a bridge between Codex and another program. In this repo, Codex does not
edit MuseScore directly. Codex calls MCP tools, the Python MCP server translates
those calls into WebSocket messages, and the MuseScore plugin applies those
commands to the currently open score.

The flow is:

```text
Codex CLI
  -> MuseScore MCP server, Python
  -> local WebSocket ws://localhost:8765
  -> MuseScore QML plugin
  -> currently open MuseScore score
```

There are two different layers:

1. The Python MCP server exposes tools to Codex.
2. The MuseScore QML plugin runs inside MuseScore and reads/writes the score.

## Code Locations

Python MCP server entrypoint:

```text
/Users/cristianbanuelos/repos/mcp-musescore/server.py
```

Python MCP tools:

```text
/Users/cristianbanuelos/repos/mcp-musescore/src/tools/
```

MuseScore WebSocket client:

```text
/Users/cristianbanuelos/repos/mcp-musescore/src/client/websocket_client.py
```

MuseScore QML plugin source:

```text
/Users/cristianbanuelos/repos/mcp-musescore/musescore-mcp-websocket.qml
```

Installed MuseScore QML plugin:

```text
/Users/cristianbanuelos/Documents/MuseScore4/Plugins/musescore-mcp-websocket.qml
```

Analysis/annotation script:

```text
/Users/cristianbanuelos/repos/mcp-musescore/analyze_musescore_score.py
```

Python virtual environment:

```text
/Users/cristianbanuelos/repos/mcp-musescore/.venv
```

Codex MCP config:

```text
/Users/cristianbanuelos/.codex/config.toml
```

## Reload Rules

Python-only MCP changes usually require restarting Codex CLI, because Codex loads
the MCP server when the session starts.

Examples of Python MCP changes:

- Editing `server.py`
- Adding or changing files in `src/tools/`
- Adding dependencies to `requirements.txt`

MuseScore plugin changes require copying the QML file into the MuseScore plugin
folder, then reloading the plugin inside MuseScore.

Examples of MuseScore plugin changes:

- Editing `musescore-mcp-websocket.qml`
- Adding new WebSocket command handlers
- Changing how commands edit the score

## Update Flow

From this repo:

```bash
cd /Users/cristianbanuelos/repos/mcp-musescore
git pull
.venv/bin/pip install -r requirements.txt
cp musescore-mcp-websocket.qml /Users/cristianbanuelos/Documents/MuseScore4/Plugins/musescore-mcp-websocket.qml
```

Then:

1. Restart Codex CLI if Python MCP tools changed.
2. In MuseScore, use `Plugins -> Reload Plugins`, or quit and reopen MuseScore.
3. Open the target score.
4. Run the MuseScore MCP plugin from the `Plugins` menu.
5. Confirm it is listening on `localhost:8765`.

If anything seems stale, use the reliable reset:

1. Quit MuseScore.
2. Reopen MuseScore.
3. Open the score.
4. Run the MCP plugin.
5. Restart Codex CLI.

## Verifying The Plugin

Check whether MuseScore is listening on the WebSocket port:

```bash
lsof -nP -iTCP:8765
```

Run the basic WebSocket test:

```bash
cd /Users/cristianbanuelos/repos/mcp-musescore
.venv/bin/python test_ws.py
```

## Analysis Demo

The analysis script reads the currently open score through the MuseScore plugin.
It can produce a local HTML report and optionally add analysis annotations back
into the score.

Read-only report:

```bash
cd /Users/cristianbanuelos/repos/mcp-musescore
.venv/bin/python analyze_musescore_score.py --output-dir output/musescore-analysis
```

Write annotations into the open score:

```bash
cd /Users/cristianbanuelos/repos/mcp-musescore
.venv/bin/python analyze_musescore_score.py --output-dir output/musescore-analysis --annotate
```

The generated HTML report also includes a live bridge. When the MuseScore MCP
plugin is running, open the report in a browser and use the `Live MuseScore
Bridge` controls to:

- connect to `ws://localhost:8765`;
- move a playhead over the piano roll;
- start approximate playback tracking from the current selection;
- toggle MuseScore playback from the report;
- select notes/ranges in MuseScore and see a selected-note pitch diagram update
  in the HTML report.

The live bridge has an in-page `Live bridge debug` panel. Open it to see every
WebSocket command and response. Browser developer tools are also useful:

- Safari: `Develop -> Show Web Inspector`
- Chrome/Edge: `View -> Developer -> Developer Tools`

The live bridge requires the updated QML plugin. If `getLivePosition` or
`getSelectedNotes` returns `Unknown command`, quit and reopen MuseScore, then run
the `musescore-mcp-websocket` plugin again.

Playback tracking has two modes. If MuseScore exposes a live playback cursor,
the report follows it. If not, use the report's `Play/Pause MuseScore` button or
`Start tracking from selection`, and set the BPM field to match MuseScore's
toolbar tempo. For the current Fur Elise report this defaults to `72`.

Useful output files:

```text
output/musescore-analysis/analysis-report.html
output/musescore-analysis/score.json
output/musescore-analysis/events.json
output/musescore-analysis/annotations.json
output/musescore-analysis/annotation-result.json
```

## What The Analysis Script Does

The script currently:

- Fetches the open score through `getScore`.
- Normalizes notes/rests into event data.
- Estimates ticks per quarter note.
- Reconstructs a `music21` score when possible.
- Infers key.
- Labels harmony and Roman numerals.
- Finds melodic range, climax, intervals, and repeated interval motifs.
- Summarizes texture and register by measure.
- Adds heuristic Schenkerian-style labels.
- Generates an HTML report with tables and a piano-roll style SVG diagram.
- Optionally sends text annotations back into MuseScore.

## Annotation Tools Added

The MCP server now exposes annotation-oriented tools:

```text
add_staff_text
add_system_text
annotate_analysis_batch
add_analysis_lyrics
```

The MuseScore plugin receives matching WebSocket commands:

```text
addStaffText
addSystemText
annotateAnalysisBatch
getLivePosition
getSelectedNotes
startPlaybackTracking
stopPlaybackTracking
togglePlayback
```

These commands are implemented in both layers:

```text
server.py
src/tools/annotations.py
musescore-mcp-websocket.qml
```

## Practical Prompt Ideas

Once the plugin is running and Codex has loaded the MCP server, useful prompts
include:

- Analyze the currently open score and annotate harmonic functions measure by measure.
- Add Roman numeral labels above each measure.
- Find repeated motifs and mark their appearances.
- Produce an HTML analysis report with a piano roll and chord progression table.
- Identify melodic climax points and annotate them in the score.
- Create a Schenkerian-style foreground reduction plan for this score.
- Compare phrase density across sections and label formal boundaries.

## Troubleshooting

If Codex cannot see new MCP tools:

- Restart Codex CLI.
- Check `/Users/cristianbanuelos/.codex/config.toml`.
- Confirm the MCP server points to this repo's `.venv/bin/python` and `server.py`.

If Codex can see tools but MuseScore does not respond:

- Make sure MuseScore is open.
- Make sure a score is open.
- Run the MuseScore MCP plugin from the `Plugins` menu.
- Check that port `8765` is listening.
- Reload the MuseScore plugin if QML changed.

If annotations do not appear:

- Confirm the installed QML plugin is the latest copy from this repo.
- Reload plugins or restart MuseScore.
- Run the plugin again after opening the score.
- Run the analysis script with `--annotate`.
