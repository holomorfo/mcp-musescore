#!/usr/bin/env python3
"""Analyze the open MuseScore score and optionally annotate it.

This script talks directly to the MuseScore QML WebSocket plugin. It is designed
to be useful even before a Codex session has reloaded the corresponding MCP
tools.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import websockets

try:
    from music21 import chord, key, meter, note, roman, stream
except ImportError:  # pragma: no cover - handled at runtime
    chord = key = meter = note = roman = stream = None


HOST = "localhost"
PORT = 8765
DEFAULT_OUTPUT_DIR = Path("output/musescore-analysis")


@dataclass
class Event:
    measure: int
    staff: int
    voice: int
    start_tick: int
    duration_ticks: int
    offset_quarters: float
    duration_quarters: float
    pitches: list[int]
    pitch_names: list[str]
    kind: str


async def ws_command(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    async with websockets.connect(f"ws://{HOST}:{PORT}") as ws:
        await ws.send(json.dumps({"action": action, "params": params or {}}))
        return json.loads(await ws.recv())


def unwrap_score(response: dict[str, Any]) -> dict[str, Any]:
    if response.get("status") == "success" and isinstance(response.get("result"), dict):
        result = response["result"]
        if "analysis" in result:
            return result["analysis"]
        if "currentScore" in result:
            return result["currentScore"]
    if "analysis" in response:
        return response["analysis"]
    raise RuntimeError(f"Unexpected getScore response: {str(response)[:500]}")


def score_display_name(score: dict[str, Any], explicit_name: str | None = None) -> str:
    if explicit_name:
        return explicit_name
    for field in ("title", "workTitle", "movementTitle", "fileName", "name"):
        value = score.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "Untitled MuseScore score"


def estimate_ticks_per_quarter(score: dict[str, Any]) -> float:
    measures = score.get("measures", [])
    # MuseScore uses 480 ticks per quarter in the exported plugin data. Do not
    # infer TPQ from the first measure span: pickup measures can be short, as in
    # Fur Elise, which made the live playback clock run far too slowly.
    default_tpq = 480.0
    spans = [
        int(b.get("startTick", 0)) - int(a.get("startTick", 0))
        for a, b in zip(measures, measures[1:])
        if int(b.get("startTick", 0)) > int(a.get("startTick", 0))
    ]
    if spans:
        common_span, _ = Counter(spans).most_common(1)[0]
        if common_span >= default_tpq:
            return default_tpq
    durations = [
        el.get("durationTicks", 0)
        for measure in measures[:8]
        for staff_events in measure.get("elements", {}).values()
        for el in staff_events
        if el.get("durationTicks", 0) > 0
    ]
    if durations and max(durations) >= default_tpq:
        return default_tpq
    return default_tpq


def midi_name(midi: int) -> str:
    names = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
    return f"{names[midi % 12]}{midi // 12 - 1}"


def normalize_events(score: dict[str, Any]) -> tuple[list[Event], float]:
    ticks_per_quarter = estimate_ticks_per_quarter(score)
    events: list[Event] = []
    for measure in score.get("measures", []):
        measure_no = int(measure["measure"])
        measure_start = int(measure["startTick"])
        for staff_key, staff_events in measure.get("elements", {}).items():
            staff = int(staff_key.replace("staff", ""))
            for el in staff_events:
                pitches = [int(n["pitchMidi"]) for n in el.get("notes", [])]
                names = [n.get("pitchName") or midi_name(p) for n, p in zip(el.get("notes", []), pitches)]
                start_tick = int(el.get("startTick", measure_start))
                duration_ticks = int(el.get("durationTicks", 0))
                events.append(Event(
                    measure=measure_no,
                    staff=staff,
                    voice=int(el.get("voice", 0)),
                    start_tick=start_tick,
                    duration_ticks=duration_ticks,
                    offset_quarters=(start_tick - measure_start) / ticks_per_quarter,
                    duration_quarters=duration_ticks / ticks_per_quarter if ticks_per_quarter else 0,
                    pitches=pitches,
                    pitch_names=names,
                    kind=el.get("name", "Unknown"),
                ))
    return events, ticks_per_quarter


def build_music21_score(score: dict[str, Any], events: list[Event]) -> Any:
    if stream is None:
        return None
    s = stream.Score()
    staves = score.get("staves", [])
    by_staff: dict[int, list[Event]] = defaultdict(list)
    for event in events:
        by_staff[event.staff].append(event)

    for staff_idx in range(max(by_staff.keys(), default=-1) + 1):
        p = stream.Part()
        name = staves[staff_idx].get("shortName") or staves[staff_idx].get("name") if staff_idx < len(staves) else f"staff{staff_idx}"
        p.id = name or f"staff{staff_idx}"
        p.append(meter.TimeSignature("4/4"))
        for event in sorted(by_staff.get(staff_idx, []), key=lambda e: (e.start_tick, e.voice)):
            offset = (event.measure - 1) * 4.0 + event.offset_quarters
            ql = max(event.duration_quarters, 0.25)
            if event.kind == "Rest" or not event.pitches:
                obj = note.Rest(quarterLength=ql)
            elif len(event.pitches) == 1:
                obj = note.Note(event.pitches[0], quarterLength=ql)
            else:
                obj = chord.Chord(event.pitches, quarterLength=ql)
            p.insert(offset, obj)
        s.insert(0, p)
    return s


def analyze_harmony(score: dict[str, Any], events: list[Event], m21_score: Any) -> tuple[list[dict[str, Any]], str]:
    measures = score.get("measures", [])
    inferred_key = "C minor"
    if m21_score is not None:
        try:
            inferred_key = str(m21_score.analyze("key"))
        except Exception:
            inferred_key = "C minor"
    key_obj = key.Key(inferred_key.split()[0], inferred_key.split()[1] if " " in inferred_key else "major") if key else None

    rows = []
    for measure in measures:
        measure_no = int(measure["measure"])
        pcs = []
        pitches = []
        for event in events:
            if event.measure == measure_no:
                pitches.extend(event.pitches)
                pcs.extend([p % 12 for p in event.pitches])
        if not pcs:
            rows.append({"measure": measure_no, "chord": "rest/sparse", "roman": "", "pitches": []})
            continue
        common = [pc for pc, _ in Counter(pcs).most_common(5)]
        chord_obj = chord.Chord(sorted(set(pitches))) if chord else None
        chord_name = chord_obj.pitchedCommonName if chord_obj is not None else "pitch set " + ",".join(map(str, common))
        rn = ""
        if chord_obj is not None and roman is not None and key_obj is not None:
            try:
                rn = str(roman.romanNumeralFromChord(chord_obj, key_obj).figure)
            except Exception:
                rn = ""
        rows.append({
            "measure": measure_no,
            "chord": chord_name,
            "roman": rn,
            "pitches": sorted(set(midi_name(p) for p in pitches)),
        })
    return rows, inferred_key


def analyze_melody(events: list[Event]) -> dict[str, Any]:
    melodic_events = [e for e in events if e.pitches]
    if not melodic_events:
        return {"summary": "No pitched material found.", "motifs": []}
    top_staff = min(e.staff for e in melodic_events)
    line = [e.pitches[-1] for e in melodic_events if e.staff == top_staff]
    if len(line) < 4:
        line = [e.pitches[-1] for e in melodic_events]
    intervals = [line[i + 1] - line[i] for i in range(len(line) - 1)]
    motif_counter = Counter(tuple(intervals[i:i + 3]) for i in range(max(0, len(intervals) - 2)))
    motifs = [
        {"intervals": list(k), "count": v}
        for k, v in motif_counter.most_common(8)
        if v > 1
    ]
    leaps = [abs(i) for i in intervals if abs(i) > 2]
    return {
        "staff": top_staff,
        "ambitus": f"{midi_name(min(line))} to {midi_name(max(line))}",
        "climax": midi_name(max(line)),
        "intervals": intervals,
        "step_count": sum(1 for i in intervals if abs(i) <= 2),
        "leap_count": len(leaps),
        "motifs": motifs,
    }


def analyze_texture(score: dict[str, Any], events: list[Event]) -> list[dict[str, Any]]:
    by_measure = defaultdict(list)
    for e in events:
        by_measure[e.measure].append(e)
    rows = []
    for measure in score.get("measures", []):
        measure_no = int(measure["measure"])
        pitched = [e for e in by_measure[measure_no] if e.pitches]
        active_staves = sorted(set(e.staff for e in pitched))
        density = sum(len(e.pitches) for e in pitched)
        rows.append({
            "measure": measure_no,
            "active_staves": active_staves,
            "density": density,
            "register": "" if not pitched else f"{midi_name(min(p for e in pitched for p in e.pitches))}-{midi_name(max(p for e in pitched for p in e.pitches))}",
        })
    return rows


def schenkerian_heuristic(events: list[Event], harmony: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pitched = [e for e in events if e.pitches]
    by_measure = defaultdict(list)
    for e in pitched:
        by_measure[e.measure].append(e)
    rows = []
    for h in harmony:
        measure = h["measure"]
        events_here = by_measure.get(measure, [])
        if not events_here:
            label = "structural rest / connective space"
        else:
            highest = max(p for e in events_here for p in e.pitches)
            bass = min(p for e in events_here for p in e.pitches)
            label = f"FG: upper {midi_name(highest)}, bass {midi_name(bass)}; likely prolongation of {h['roman'] or h['chord']}"
        rows.append({"measure": measure, "label": label})
    return rows


def make_annotations(
    harmony: list[dict[str, Any]],
    melody: dict[str, Any],
    schenker: list[dict[str, Any]],
    limit: int,
    start_measure: int,
) -> list[dict[str, Any]]:
    annotations = []
    selected_harmony = [h for h in harmony if h["measure"] >= start_measure]
    selected_schenker = [s for s in schenker if s["measure"] >= start_measure]
    if limit > 0:
        selected_harmony = selected_harmony[:limit]
        selected_schenker = selected_schenker[:limit]

    for h in selected_harmony:
        label = f"H: {h['roman'] or h['chord']}"
        annotations.append({"measure": h["measure"], "staff": 0, "kind": "staff", "text": label[:80]})
    for s in selected_schenker:
        annotations.append({"measure": s["measure"], "staff": 0, "kind": "staff", "text": s["label"][:80]})
    if start_measure <= 1 and melody.get("motifs"):
        motif = melody["motifs"][0]
        annotations.append({
            "measure": 1,
            "staff": int(melody.get("staff", 0)),
            "kind": "staff",
            "text": f"Motif x intervals {motif['intervals']} repeats {motif['count']}x",
        })
    return annotations


def harmony_text(row: dict[str, Any]) -> str:
    return str(row.get("roman") or row.get("chord") or "n/a")


def harmony_color(label: str) -> str:
    label_lower = label.lower()
    if label_lower.startswith("i") and not label_lower.startswith("ii"):
        return "#2563eb"
    if label_lower.startswith("v") or "v7" in label_lower:
        return "#dc2626"
    if "iv" in label_lower or "ii" in label_lower:
        return "#059669"
    if "iii" in label_lower or "vi" in label_lower:
        return "#7c3aed"
    if "bii" in label_lower or "#" in label_lower:
        return "#ea580c"
    return "#475569"


def motif_occurrences(events: list[Event], motif: list[int], max_measure: int) -> list[tuple[Event, Event]]:
    if not motif:
        return []
    top_staff_events = [
        e for e in sorted(events, key=lambda item: (item.start_tick, item.staff, item.voice))
        if e.pitches and e.staff == min((x.staff for x in events if x.pitches), default=0) and e.measure <= max_measure
    ]
    occurrences: list[tuple[Event, Event]] = []
    for idx in range(0, max(0, len(top_staff_events) - len(motif))):
        window = top_staff_events[idx:idx + len(motif) + 1]
        intervals = [window[i + 1].pitches[-1] - window[i].pitches[-1] for i in range(len(window) - 1)]
        if intervals == motif:
            occurrences.append((window[0], window[-1]))
    return occurrences[:24]


def score_tick_bounds(score: dict[str, Any], events: list[Event], max_measure: int) -> tuple[list[int], int]:
    starts = [
        int(measure.get("startTick", 0))
        for measure in score.get("measures", [])[:max_measure]
    ]
    if not starts:
        starts = [0]
    event_end = max((e.start_tick + e.duration_ticks for e in events), default=starts[-1] + 1)
    if len(starts) > 1:
        spans = [b - a for a, b in zip(starts, starts[1:]) if b > a]
        fallback_span = int(sorted(spans)[len(spans) // 2]) if spans else 1
    else:
        fallback_span = max(1, event_end - starts[-1])
    end_tick = max(event_end, starts[-1] + fallback_span)
    return starts, end_tick


def x_for_tick(tick: int | float, left: float, x_scale: float) -> float:
    return left + max(0, tick) * x_scale


def measure_notes_payload(events: list[Event], harmony: list[dict[str, Any]], texture: list[dict[str, Any]], max_measure: int) -> list[dict[str, Any]]:
    harmony_lookup = {int(row["measure"]): harmony_text(row) for row in harmony}
    texture_lookup = {int(row["measure"]): row for row in texture}
    payload = []
    for measure in range(1, max_measure + 1):
        pitched = [e for e in events if e.measure == measure and e.pitches]
        notes = []
        for event in pitched:
            for pitch, name in zip(event.pitches, event.pitch_names):
                notes.append({
                    "pitchMidi": pitch,
                    "pitchName": name or midi_name(pitch),
                    "staff": event.staff,
                    "voice": event.voice,
                    "tick": event.start_tick,
                })
        unique_notes = sorted({(note["pitchMidi"], note["pitchName"]) for note in notes})
        payload.append({
            "measure": measure,
            "harmony": harmony_lookup.get(measure, ""),
            "density": texture_lookup.get(measure, {}).get("density", 0),
            "register": texture_lookup.get(measure, {}).get("register", ""),
            "notes": notes[:80],
            "uniqueNotes": [
                {"pitchMidi": pitch, "pitchName": name}
                for pitch, name in unique_notes
            ],
        })
    return payload


def piano_roll_svg(score: dict[str, Any], events: list[Event], harmony: list[dict[str, Any]], melody: dict[str, Any], max_measure: int) -> str:
    pitched = [e for e in events if e.pitches and e.measure <= max_measure]
    if not pitched:
        return "<p>No pitched events available.</p>"
    min_pitch = min(p for e in pitched for p in e.pitches)
    max_pitch = max(p for e in pitched for p in e.pitches)
    measure_starts, end_tick = score_tick_bounds(score, events, max_measure)
    width = max(1400, max_measure * 34 + 100)
    height = max(360, (max_pitch - min_pitch + 1) * 8 + 120)
    x_scale = (width - 80) / max(1, end_tick)
    y_scale = (height - 120) / max(1, max_pitch - min_pitch + 1)
    palette = ["#3b82f6", "#ef4444", "#10b981", "#f59e0b", "#8b5cf6", "#14b8a6", "#f97316"]
    left = 50
    top = 56
    bottom = height - 42

    defs = """
    <defs>
      <marker id="arrow" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto">
        <path d="M0,0 L0,6 L7,3 z" fill="#334155"/>
      </marker>
    </defs>
    """

    zones = []
    phrase_arcs = []
    for phrase_start in range(1, max_measure + 1, 8):
        phrase_end = min(max_measure, phrase_start + 7)
        x1 = x_for_tick(measure_starts[phrase_start - 1], left, x_scale)
        phrase_end_tick = measure_starts[phrase_end] if phrase_end < len(measure_starts) else end_tick
        x2 = x_for_tick(phrase_end_tick, left, x_scale)
        mid = (x1 + x2) / 2
        y = 28 if (phrase_start // 8) % 2 == 0 else 38
        phrase_arcs.append(
            f'<path d="M{x1:.1f},{y:.1f} Q{mid:.1f},{y - 28:.1f} {x2:.1f},{y:.1f}" '
            f'fill="none" stroke="#0f766e" stroke-width="2.2"/>'
            f'<text x="{mid:.1f}" y="{max(13, y - 18):.1f}" text-anchor="middle" '
            f'font-size="11" fill="#0f766e">phrase group m{phrase_start}-{phrase_end}</text>'
        )

    harmony_lookup = {int(h["measure"]): h for h in harmony}
    for m in range(1, max_measure + 1):
        label = harmony_text(harmony_lookup.get(m, {}))
        color = harmony_color(label)
        x = x_for_tick(measure_starts[m - 1], left, x_scale)
        measure_end = measure_starts[m] if m < len(measure_starts) else end_tick
        w = max(2, (measure_end - measure_starts[m - 1]) * x_scale)
        opacity = 0.09 if m % 2 else 0.14
        zones.append(
            f'<rect x="{x:.1f}" y="{top - 8:.1f}" width="{w:.1f}" height="{bottom - top + 16:.1f}" '
            f'fill="{color}" opacity="{opacity}"><title>m{m}: {html.escape(label)}</title></rect>'
        )
        if m <= max_measure:
            zones.append(
                f'<text x="{x + 3:.1f}" y="{top - 14:.1f}" font-size="9" fill="{color}">'
                f'{html.escape(label[:12])}</text>'
            )

    rects = []
    for e in pitched:
        x = x_for_tick(e.start_tick, left, x_scale)
        w = max(2, e.duration_ticks * x_scale)
        for p in e.pitches:
            y = top + (max_pitch - p) * y_scale
            color = palette[e.staff % len(palette)]
            rects.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{max(4, y_scale - 1):.1f}" fill="{color}" opacity="0.75"><title>m{e.measure} staff{e.staff} {midi_name(p)}</title></rect>')

    grid = []
    for m in range(1, max_measure + 1):
        x = x_for_tick(measure_starts[m - 1], left, x_scale)
        stroke = "#cbd5e1" if (m - 1) % 4 == 0 else "#e5e7eb"
        grid.append(f'<line x1="{x:.1f}" y1="{top - 8:.1f}" x2="{x:.1f}" y2="{bottom:.1f}" stroke="{stroke}"/>')
        grid.append(f'<text x="{x + 3:.1f}" y="{height - 12}" font-size="10">m{m}</text>')

    motif_paths = []
    motifs = melody.get("motifs") or []
    motif = motifs[0]["intervals"] if motifs else []
    for idx, (start, end) in enumerate(motif_occurrences(events, motif, max_measure)):
        x1 = x_for_tick(start.start_tick, left, x_scale)
        x2 = x_for_tick(end.start_tick + end.duration_ticks, left, x_scale)
        peak_pitch = max(start.pitches + end.pitches)
        y = max(48, top + (max_pitch - peak_pitch) * y_scale - 16 - (idx % 3) * 8)
        motif_paths.append(
            f'<path d="M{x1:.1f},{y:.1f} Q{(x1 + x2) / 2:.1f},{y - 18:.1f} {x2:.1f},{y:.1f}" '
            f'fill="none" stroke="#be123c" stroke-width="1.8" marker-end="url(#arrow)"/>'
        )

    legend = """
    <g transform="translate(55,18)">
      <rect x="0" y="0" width="510" height="24" rx="5" fill="#ffffff" stroke="#cbd5e1"/>
      <circle cx="14" cy="12" r="5" fill="#3b82f6"/><text x="25" y="16" font-size="12">upper staff</text>
      <circle cx="104" cy="12" r="5" fill="#ef4444"/><text x="115" y="16" font-size="12">lower staff</text>
      <line x1="205" y1="12" x2="245" y2="12" stroke="#be123c" stroke-width="2"/><text x="252" y="16" font-size="12">motif arcs</text>
      <line x1="340" y1="12" x2="380" y2="12" stroke="#0f766e" stroke-width="2"/><text x="388" y="16" font-size="12">phrase arcs</text>
    </g>
    """
    return (
        f'<div class="svg-scroll"><svg id="piano-roll-svg" data-max-measure="{max_measure}" '
        f'data-width="{width}" data-height="{height}" data-left="50" data-top="56" '
        f'data-bottom="{bottom}" data-end-tick="{end_tick}" data-measure-ticks="{",".join(str(t) for t in measure_starts)}" '
        f'viewBox="0 0 {width} {height}" width="{width}" '
        f'height="{height}" role="img">{defs}{legend}{"".join(zones)}{"".join(phrase_arcs)}'
        f'{"".join(grid)}{"".join(rects)}{"".join(motif_paths)}'
        f'<g id="live-playhead" opacity="0"><line x1="50" y1="48" x2="50" y2="{bottom}" '
        f'stroke="#111827" stroke-width="3"/><rect x="54" y="58" width="132" height="30" rx="5" '
        f'fill="#111827" opacity="0.86"/><text id="live-playhead-label" x="62" y="78" '
        f'font-size="13" fill="#fff">m1 b1</text></g></svg></div>'
    )


def live_bridge_html(ticks_per_quarter: float, max_measure: int, default_bpm: float, measure_notes: list[dict[str, Any]]) -> str:
    measure_notes_json = html.escape(json.dumps(measure_notes), quote=False)
    return f"""
<div class="live-panel">
  <div class="live-controls">
    <button type="button" id="live-connect">Connect live</button>
    <button type="button" id="live-start">Start tracking from selection</button>
    <button type="button" id="live-toggle">Play/Pause MuseScore</button>
    <button type="button" id="live-stop">Stop tracking</button>
    <label>BPM <input id="live-bpm" type="number" value="{default_bpm:g}" min="20" max="300" step="1"></label>
    <span id="live-status">Not connected</span>
  </div>
  <div class="live-grid">
    <section>
      <h3>Playback Follow</h3>
      <p id="live-position">No live position yet.</p>
      <p class="small">If MuseScore exposes a real playback cursor, the report follows it. Otherwise the bridge uses a synchronized clock started from the current selection.</p>
    </section>
    <section>
      <h3>Selected Notes</h3>
      <div id="selected-notes-summary">Select notes or a range in MuseScore.</div>
      <svg id="selected-notes-diagram" viewBox="0 0 420 160" width="100%" height="160" role="img"></svg>
      <div id="selected-circle-message" class="circle-message empty">Select notes to project pitch classes on the circle.</div>
      <svg id="selected-circle-diagram" viewBox="0 0 240 240" width="100%" height="240" role="img"></svg>
      <div id="selected-circle-summary" class="circle-summary">No pitch classes mapped.</div>
    </section>
    <section>
      <h3>Current Playing Measure</h3>
      <div id="current-measure-summary">Start live tracking to inspect the active measure.</div>
      <svg id="current-measure-diagram" viewBox="0 0 520 180" width="100%" height="180" role="img"></svg>
      <div id="current-circle-message" class="circle-message empty">Start live tracking to project the active measure.</div>
      <svg id="current-circle-diagram" viewBox="0 0 240 240" width="100%" height="240" role="img"></svg>
      <div id="current-circle-summary" class="circle-summary">No pitch classes mapped.</div>
    </section>
  </div>
  <details class="live-debug">
    <summary>Live bridge debug</summary>
    <pre id="live-debug-log">No live messages yet.</pre>
  </details>
</div>
<script id="measure-notes-data" type="application/json">{measure_notes_json}</script>
<script>
(function () {{
  const ticksPerQuarter = {ticks_per_quarter};
  const maxMeasure = {max_measure};
  const measureNotes = JSON.parse(document.getElementById("measure-notes-data").textContent);
  const statusEl = document.getElementById("live-status");
  const positionEl = document.getElementById("live-position");
  const summaryEl = document.getElementById("selected-notes-summary");
  const notesSvg = document.getElementById("selected-notes-diagram");
  const selectedCircleMessage = document.getElementById("selected-circle-message");
  const selectedCircleSvg = document.getElementById("selected-circle-diagram");
  const selectedCircleSummary = document.getElementById("selected-circle-summary");
  const currentMeasureSummary = document.getElementById("current-measure-summary");
  const currentMeasureSvg = document.getElementById("current-measure-diagram");
  const currentCircleMessage = document.getElementById("current-circle-message");
  const currentCircleSvg = document.getElementById("current-circle-diagram");
  const currentCircleSummary = document.getElementById("current-circle-summary");
  const pianoSvg = document.getElementById("piano-roll-svg");
  const playhead = document.getElementById("live-playhead");
  const playheadLabel = document.getElementById("live-playhead-label");
  const bpmInput = document.getElementById("live-bpm");
  const debugLog = document.getElementById("live-debug-log");
  let ws = null;
  let requestId = 1;
  let polling = null;
  let pollingBusy = false;
  let commandQueue = Promise.resolve();
  const debugLines = [];
  const pitchClassLabels = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"];
  const chordPitchClassLabels = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const circleOrder = [0, 7, 2, 9, 4, 11, 6, 1, 8, 3, 10, 5];
  const chordTemplates = [
    {{ quality: "maj", intervals: [0, 4, 7] }},
    {{ quality: "min", intervals: [0, 3, 7] }},
    {{ quality: "dim", intervals: [0, 3, 6] }},
    {{ quality: "aug", intervals: [0, 4, 8] }},
    {{ quality: "sus2", intervals: [0, 2, 7] }},
    {{ quality: "sus4", intervals: [0, 5, 7] }},
    {{ quality: "7", intervals: [0, 4, 7, 10] }},
    {{ quality: "maj7", intervals: [0, 4, 7, 11] }},
    {{ quality: "min7", intervals: [0, 3, 7, 10] }},
    {{ quality: "m7b5", intervals: [0, 3, 6, 10] }},
    {{ quality: "dim7", intervals: [0, 3, 6, 9] }}
  ];

  function logDebug(message, payload) {{
    const text = payload === undefined ? message : `${{message}} ${{JSON.stringify(payload).slice(0, 800)}}`;
    debugLines.push(`${{new Date().toLocaleTimeString()}} ${{text}}`);
    while (debugLines.length > 80) debugLines.shift();
    debugLog.textContent = debugLines.join("\\n");
  }}

  function setStatus(text, ok) {{
    statusEl.textContent = text;
    statusEl.className = ok ? "ok" : "warn";
    logDebug(ok ? "STATUS" : "WARN", text);
  }}

  function handlePushPosition(pos) {{
    logDebug("PUSH playPosition", pos);
    updatePlayhead(pos);
  }}

  function connect() {{
    if (ws && ws.readyState === WebSocket.OPEN) return Promise.resolve();
    return new Promise((resolve, reject) => {{
      ws = new WebSocket("ws://localhost:8765");
      ws.onopen = () => {{
        setStatus("Connected to MuseScore MCP", true);
        if (!polling) polling = setInterval(pollLive, 400);
        resolve();
      }};
      ws.onerror = () => {{
        setStatus("Could not connect to ws://localhost:8765", false);
        reject(new Error("websocket error"));
      }};
      ws.onclose = () => {{
        setStatus("Disconnected", false);
        if (polling) clearInterval(polling);
        polling = null;
      }};
      ws.onmessage = (event) => {{
        let payload;
        try {{ payload = JSON.parse(event.data); }} catch (e) {{ return; }}
        if (payload.type === "playPosition") handlePushPosition(payload);
      }};
    }});
  }}

  function send(action, params) {{
    commandQueue = commandQueue
      .catch(() => {{}})
      .then(() => sendRaw(action, params));
    return commandQueue;
  }}

  function sendRaw(action, params) {{
    return connect().then(() => new Promise((resolve, reject) => {{
      const id = requestId++;
      const handler = (event) => {{
        let payload;
        try {{ payload = JSON.parse(event.data); }} catch (error) {{
          logDebug("BAD JSON", event.data);
          return;
        }}
        if (payload.type) return; // push notification — handled by ws.onmessage
        ws.removeEventListener("message", handler);
        logDebug(`RECV ${{action}}`, payload);
        if (payload.status === "error") {{
          reject(new Error(payload.message || "MCP error"));
        }} else {{
          resolve(payload.result);
        }}
      }};
      ws.addEventListener("message", handler);
      logDebug(`SEND ${{action}}`, params || {{}});
      ws.send(JSON.stringify({{ id, action, params: params || {{}} }}));
    }}));
  }}

  function tickToX(tick) {{
    const width = Number(pianoSvg.dataset.width);
    const left = Number(pianoSvg.dataset.left);
    const endTick = Number(pianoSvg.dataset.endTick || 1);
    const xScale = (width - 80) / Math.max(1, endTick);
    return left + Math.max(0, tick) * xScale;
  }}

  function updatePlayhead(position) {{
    if (!position || position.tick === undefined) return;
    const x = tickToX(position.tick);
    const bottom = Number(pianoSvg.dataset.bottom);
    playhead.setAttribute("opacity", "1");
    const line = playhead.querySelector("line");
    const rect = playhead.querySelector("rect");
    line.setAttribute("x1", x);
    line.setAttribute("x2", x);
    line.setAttribute("y2", bottom);
    rect.setAttribute("x", Math.min(x + 4, Number(pianoSvg.dataset.width) - 145));
    playheadLabel.setAttribute("x", Math.min(x + 12, Number(pianoSvg.dataset.width) - 137));
    const beat = Number(position.beat || 1).toFixed(2);
    playheadLabel.textContent = `m${{position.measure || "?"}} b${{beat}}`;
    positionEl.textContent = `tick ${{position.tick}} | measure ${{position.measure}} | beat ${{beat}} | source: ${{position.source}}`;
    drawCurrentMeasure(position.measure);
  }}

  function normalizePc(value) {{
    return ((Number(value) % 12) + 12) % 12;
  }}

  function clamp01(value) {{
    return Math.max(0, Math.min(1, value));
  }}

  function scoreChordMatch(intervalSet, template) {{
    const templateSet = new Set(template.intervals);
    let overlap = 0;
    intervalSet.forEach((value) => {{
      if (templateSet.has(value)) overlap += 1;
    }});
    const intervalCount = Math.max(intervalSet.size, 1);
    const templateCount = Math.max(template.intervals.length, 1);
    const coverage = overlap / templateCount;
    const purity = overlap / intervalCount;
    const sizePenalty = Math.abs(intervalCount - templateCount) * 0.08;
    return {{ score: clamp01(0.65 * coverage + 0.35 * purity - sizePenalty), overlap }};
  }}

  function estimateChordFromMidi(midiValues) {{
    const pitchClasses = [...new Set((midiValues || [])
      .filter((midi) => Number.isFinite(Number(midi)))
      .map((midi) => normalizePc(Number(midi))))].sort((a, b) => a - b);
    if (!pitchClasses.length) return null;
    if (pitchClasses.length === 1) {{
      return {{
        label: `${{chordPitchClassLabels[pitchClasses[0]]}}:unison`,
        confidence: 1,
        pitchClasses,
        complete: true
      }};
    }}

    let best = null;
    for (let root = 0; root < 12; root += 1) {{
      const intervalSet = new Set(pitchClasses.map((pc) => normalizePc(pc - root)));
      chordTemplates.forEach((template) => {{
        const match = scoreChordMatch(intervalSet, template);
        if (!best || match.score > best.score) {{
          best = {{ root, template, score: match.score, overlap: match.overlap }};
        }}
      }});
    }}
    if (!best) return null;
    return {{
      label: `${{chordPitchClassLabels[best.root]}}:${{best.template.quality}}`,
      confidence: best.score,
      pitchClasses,
      complete: best.overlap >= best.template.intervals.length
    }};
  }}

  function parseChordRootPitchClass(label) {{
    if (!label) return null;
    const root = String(label).split(":")[0];
    const spellings = {{ C: 0, "C#": 1, Db: 1, D: 2, "D#": 3, Eb: 3, E: 4, F: 5, "F#": 6, Gb: 6, G: 7, "G#": 8, Ab: 8, A: 9, "A#": 10, Bb: 10, B: 11 }};
    return spellings[root] ?? null;
  }}

  function circleModelFromNotes(notes) {{
    const pitched = (notes || []).filter((note) => Number.isFinite(Number(note.pitchMidi)));
    if (!pitched.length) {{
      return {{
        state: "empty",
        message: "Select notes to project pitch classes on the circle.",
        tonalCenterLabel: null,
        tonalCenterPitchClass: null,
        chord: null,
        nodes: circleOrder.map((pitchClass) => ({{ pitchClass, label: pitchClassLabels[pitchClass], count: 0, active: false, intensity: 0 }}))
      }};
    }}

    const histogram = new Map();
    pitched.forEach((note) => {{
      const pc = normalizePc(note.pitchMidi);
      histogram.set(pc, (histogram.get(pc) || 0) + 1);
    }});
    const ranked = [...histogram.entries()].sort((a, b) => b[1] - a[1]);
    const strongestPitchClass = ranked[0]?.[0] ?? null;
    const strongestCount = ranked[0]?.[1] ?? 0;
    const secondCount = ranked[1]?.[1] ?? 0;
    const chord = estimateChordFromMidi(pitched.map((note) => Number(note.pitchMidi)));
    const chordRootPitchClass = parseChordRootPitchClass(chord?.label);
    const stableByHistogram = strongestCount > secondCount;
    const stableByChord = Boolean(chord && chordRootPitchClass != null && chord.confidence >= 0.65 && histogram.size >= 3);
    const tonalCenterPitchClass = stableByChord ? chordRootPitchClass : strongestPitchClass;
    const tonalCenterLabel = tonalCenterPitchClass == null ? null : `${{pitchClassLabels[tonalCenterPitchClass]}} (${{tonalCenterPitchClass}})`;
    const state = stableByHistogram || stableByChord ? "stable" : "ambiguous";
    const maxCount = Math.max(...histogram.values(), 1);
    let message = `${{histogram.size}} pitch classes mapped from ${{pitched.length}} notes.`;
    if (state === "stable" && tonalCenterLabel) {{
      message = `Tonal center leans to ${{tonalCenterLabel}}.`;
    }} else if (state === "ambiguous") {{
      message = `${{histogram.size}} pitch classes detected; tonal center is ambiguous.`;
    }}

    return {{
      state,
      message,
      tonalCenterLabel,
      tonalCenterPitchClass,
      chord,
      nodes: circleOrder.map((pitchClass) => {{
        const count = histogram.get(pitchClass) || 0;
        return {{
          pitchClass,
          label: pitchClassLabels[pitchClass],
          count,
          active: count > 0,
          intensity: count > 0 ? count / maxCount : 0
        }};
      }})
    }};
  }}

  function renderCircleModel(svg, messageNode, summaryNode, model, contextLabel) {{
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const ns = "http://www.w3.org/2000/svg";
    function el(name, attrs, text) {{
      const node = document.createElementNS(ns, name);
      Object.entries(attrs || {{}}).forEach(([key, value]) => node.setAttribute(key, value));
      if (text !== undefined) node.textContent = text;
      return node;
    }}

    messageNode.textContent = model.message;
    messageNode.className = `circle-message ${{model.state}}`;

    svg.appendChild(el("circle", {{ cx: 120, cy: 120, r: 86, fill: "#f8fafc", stroke: "#cbd5e1", "stroke-width": 1.4 }}));
    svg.appendChild(el("text", {{ x: 120, y: 116, "text-anchor": "middle", "font-size": 13, "font-weight": 700, fill: "#0f172a" }}, "Circle"));
    svg.appendChild(el("text", {{ x: 120, y: 133, "text-anchor": "middle", "font-size": 11, fill: "#475569" }}, contextLabel || "Pitch classes"));

    model.nodes.forEach((node, index) => {{
      const angle = (index / model.nodes.length) * (Math.PI * 2) - Math.PI / 2;
      const x = 120 + Math.cos(angle) * 82;
      const y = 120 + Math.sin(angle) * 82;
      const activeFill = `rgba(37, 99, 235, ${{0.32 + node.intensity * 0.62}})`;
      const fill = node.active ? activeFill : "#e2e8f0";
      const stroke = node.pitchClass === model.tonalCenterPitchClass ? "#10b981" : (node.active ? "#1d4ed8" : "#cbd5e1");
      const strokeWidth = node.pitchClass === model.tonalCenterPitchClass ? 4 : 1.4;
      svg.appendChild(el("circle", {{ cx: x.toFixed(1), cy: y.toFixed(1), r: node.active ? 17 : 14, fill, stroke, "stroke-width": strokeWidth }}));
      svg.appendChild(el("text", {{ x: x.toFixed(1), y: (y + 4).toFixed(1), "text-anchor": "middle", "font-size": 12, "font-weight": 700, fill: node.active ? "#ffffff" : "#475569" }}, node.label));
      if (node.count > 1) {{
        svg.appendChild(el("text", {{ x: (x + 12).toFixed(1), y: (y - 12).toFixed(1), "text-anchor": "middle", "font-size": 10, fill: "#0f172a" }}, String(node.count)));
      }}
    }});

    const activeNodes = model.nodes.filter((node) => node.active);
    const counts = activeNodes.map((node) => `${{node.label}}:${{node.count}}`).join(" ");
    const chordText = model.chord ? `${{model.chord.label}} (${{Math.round(model.chord.confidence * 100)}}%)` : "n/a";
    summaryNode.innerHTML = `
      <strong>Circle analysis:</strong> ${{model.tonalCenterLabel || "no tonal center"}}<br>
      chord estimate: ${{chordText}}<br>
      pitch-class counts: ${{counts || "none"}}
    `;
  }}

  function flattenNotes(selection) {{
    const notes = [];
    const rawElements = selection && selection.elements ? selection.elements : [];
    const elements = Array.isArray(rawElements) ? rawElements : Object.values(rawElements);
    elements.forEach((el) => {{
      if (!el) return;
      if (el.pitchMidi !== undefined) {{
        notes.push({{ pitchMidi: el.pitchMidi, pitchName: el.pitchName || String(el.pitchMidi) }});
      }}
      const rawNotes = el.notes || [];
      const noteList = Array.isArray(rawNotes) ? rawNotes : Object.values(rawNotes);
      noteList.forEach((note) => {{
        if (note && note.pitchMidi !== undefined) notes.push(note);
      }});
    }});
    return notes.filter((note) => note.pitchMidi !== undefined);
  }}

  function drawSelectedNotes(selection) {{
    const notes = flattenNotes(selection);
    while (notesSvg.firstChild) notesSvg.removeChild(notesSvg.firstChild);
    renderCircleModel(selectedCircleSvg, selectedCircleMessage, selectedCircleSummary, circleModelFromNotes(notes), "Selected Notes");
    const ns = "http://www.w3.org/2000/svg";
    function el(name, attrs, text) {{
      const node = document.createElementNS(ns, name);
      Object.entries(attrs || {{}}).forEach(([key, value]) => node.setAttribute(key, value));
      if (text !== undefined) node.textContent = text;
      return node;
    }}

    for (let y = 36; y <= 116; y += 16) {{
      notesSvg.appendChild(el("line", {{ x1: 24, y1: y, x2: 396, y2: y, stroke: "#cbd5e1" }}));
    }}

    if (!notes.length) {{
      summaryEl.textContent = "Select notes or a range in MuseScore.";
      notesSvg.appendChild(el("text", {{ x: 24, y: 145, fill: "#64748b", "font-size": 12 }}, "No selected notes"));
      return;
    }}

    const sorted = [...notes].sort((a, b) => a.pitchMidi - b.pitchMidi);
    const minPitch = sorted[0].pitchMidi;
    const maxPitch = sorted[sorted.length - 1].pitchMidi;
    const span = Math.max(1, maxPitch - minPitch);
    const names = sorted.map((note) => `${{note.pitchName || ""}}${{note.pitchMidi}}`);
    const intervals = sorted.slice(1).map((note, index) => note.pitchMidi - sorted[index].pitchMidi);
    summaryEl.innerHTML = `
      <strong>${{notes.length}} note(s)</strong><br>
      pitches: ${{names.join(", ")}}<br>
      pitch-class set: ${{[...new Set(sorted.map((note) => note.pitchMidi % 12))].sort((a,b)=>a-b).join(", ")}}<br>
      stacked intervals: ${{intervals.length ? intervals.join(", ") : "single note"}}
    `;

    sorted.forEach((note, index) => {{
      const x = 52 + index * Math.min(52, 300 / Math.max(1, sorted.length - 1));
      const y = 122 - ((note.pitchMidi - minPitch) / span) * 86;
      notesSvg.appendChild(el("circle", {{ cx: x, cy: y, r: 9, fill: "#2563eb", opacity: "0.9" }}));
      notesSvg.appendChild(el("text", {{ x: x, y: y - 14, "text-anchor": "middle", "font-size": 11, fill: "#111827" }}, note.pitchName || String(note.pitchMidi)));
    }});
  }}

  function drawNoteCollection(svg, notes, summaryNode, title) {{
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const ns = "http://www.w3.org/2000/svg";
    function el(name, attrs, text) {{
      const node = document.createElementNS(ns, name);
      Object.entries(attrs || {{}}).forEach(([key, value]) => node.setAttribute(key, value));
      if (text !== undefined) node.textContent = text;
      return node;
    }}

    for (let y = 38; y <= 118; y += 16) {{
      svg.appendChild(el("line", {{ x1: 24, y1: y, x2: 488, y2: y, stroke: "#cbd5e1" }}));
    }}

    if (!notes.length) {{
      summaryNode.textContent = `${{title}}: no pitched notes.`;
      svg.appendChild(el("text", {{ x: 24, y: 155, fill: "#64748b", "font-size": 12 }}, "No notes"));
      return;
    }}

    const sorted = [...notes].sort((a, b) => a.pitchMidi - b.pitchMidi);
    const minPitch = sorted[0].pitchMidi;
    const maxPitch = sorted[sorted.length - 1].pitchMidi;
    const span = Math.max(1, maxPitch - minPitch);
    sorted.forEach((note, index) => {{
      const x = 44 + index * Math.min(34, 420 / Math.max(1, sorted.length - 1));
      const y = 124 - ((note.pitchMidi - minPitch) / span) * 92;
      const color = note.staff === 1 ? "#ef4444" : "#2563eb";
      svg.appendChild(el("circle", {{ cx: x, cy: y, r: 7, fill: color, opacity: "0.88" }}));
      svg.appendChild(el("text", {{ x: x, y: y - 11, "text-anchor": "middle", "font-size": 10, fill: "#111827" }}, note.pitchName || String(note.pitchMidi)));
    }});
  }}

  function drawCurrentMeasure(measureNumber) {{
    const measure = measureNotes.find((item) => item.measure === Number(measureNumber));
    if (!measure) return;
    const unique = measure.uniqueNotes || [];
    const allNotes = measure.notes || [];
    renderCircleModel(currentCircleSvg, currentCircleMessage, currentCircleSummary, circleModelFromNotes(allNotes), `Measure ${{measure.measure}}`);
    const pcs = [...new Set(unique.map((note) => note.pitchMidi % 12))].sort((a, b) => a - b);
    currentMeasureSummary.innerHTML = `
      <strong>Measure ${{measure.measure}}</strong><br>
      harmony: ${{measure.harmony || "n/a"}}<br>
      register: ${{measure.register || "n/a"}} | density: ${{measure.density}}<br>
      unique notes: ${{unique.map((note) => note.pitchName + note.pitchMidi).join(", ") || "none"}}<br>
      pitch-class set: ${{pcs.join(", ") || "none"}}
    `;
    drawNoteCollection(currentMeasureSvg, allNotes, currentMeasureSummary, `Measure ${{measure.measure}}`);
  }}

  async function pollLive() {{
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    if (pollingBusy) return;
    pollingBusy = true;
    try {{
      const position = await send("getLivePosition", {{ ticksPerQuarter }});
      updatePlayhead(position);
      const selection = await send("getSelectedNotes", {{ ticksPerQuarter }});
      drawSelectedNotes(selection);
      setStatus("Connected to MuseScore MCP", true);
    }} catch (error) {{
      setStatus(error.message, false);
      if (String(error.message).includes("Unknown command")) {{
        logDebug("TIP", "MuseScore is running an old plugin instance. Quit MuseScore completely, reopen it, open the score, and run the plugin again.");
      }}
    }} finally {{
      pollingBusy = false;
    }}
  }}

  document.getElementById("live-connect").addEventListener("click", () => connect().then(pollLive).catch(() => {{}}));
  document.getElementById("live-start").addEventListener("click", () => {{
    send("getSelectedNotes", {{ ticksPerQuarter }}).then((selection) => {{
      return send("startPlaybackTracking", {{
        tick: selection.startTick || 0,
        bpm: Number(bpmInput.value || 120),
        ticksPerQuarter
      }});
    }}).then(updatePlayhead).catch((error) => setStatus(error.message, false));
  }});
  document.getElementById("live-toggle").addEventListener("click", () => {{
    send("togglePlayback", {{ bpm: Number(bpmInput.value || 120), ticksPerQuarter }})
      .then(updatePlayhead)
      .catch((error) => setStatus(error.message, false));
  }});
  document.getElementById("live-stop").addEventListener("click", () => {{
    send("stopPlaybackTracking", {{ ticksPerQuarter }})
      .then(updatePlayhead)
      .catch((error) => setStatus(error.message, false));
  }});
}})();
</script>
"""


def chord_state_machine_svg(harmony: list[dict[str, Any]], max_measure: int) -> str:
    labels = [harmony_text(row) for row in harmony[:max_measure]]
    labels = [label for label in labels if label and label != "rest/sparse"]
    if not labels:
        return "<p>No harmonic states available.</p>"

    state_counts = Counter(labels)
    edge_counts = Counter(zip(labels, labels[1:]))
    top_states = [state for state, _ in state_counts.most_common(14)]
    filtered_edges = {
        edge: count for edge, count in edge_counts.items()
        if edge[0] in top_states and edge[1] in top_states
    }

    width = 1180
    height = 620
    cx = width / 2
    cy = height / 2 + 18
    radius = 225
    positions: dict[str, tuple[float, float]] = {}
    for idx, state in enumerate(top_states):
        angle = (2 * math.pi * idx / max(1, len(top_states))) - math.pi / 2
        positions[state] = (cx + math.cos(angle) * radius, cy + math.sin(angle) * radius)

    edges = []
    for (source, target), count in sorted(filtered_edges.items(), key=lambda item: item[1], reverse=True)[:36]:
        x1, y1 = positions[source]
        x2, y2 = positions[target]
        if source == target:
            edges.append(
                f'<path d="M{x1 - 20:.1f},{y1 - 26:.1f} C{x1 - 80:.1f},{y1 - 80:.1f} '
                f'{x1 + 80:.1f},{y1 - 80:.1f} {x1 + 20:.1f},{y1 - 26:.1f}" '
                f'fill="none" stroke="#94a3b8" stroke-width="{1 + min(count, 5):.1f}" opacity="0.65" marker-end="url(#sm-arrow)"/>'
            )
            continue
        edges.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="#64748b" stroke-width="{1 + min(count, 6):.1f}" opacity="0.55" marker-end="url(#sm-arrow)">'
            f'<title>{html.escape(source)} -> {html.escape(target)}: {count}</title></line>'
        )

    nodes = []
    for state, (x, y) in positions.items():
        count = state_counts[state]
        r = 18 + min(18, count * 2)
        color = harmony_color(state)
        nodes.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{color}" opacity="0.88">'
            f'<title>{html.escape(state)} appears {count}x</title></circle>'
            f'<text x="{x:.1f}" y="{y + 4:.1f}" text-anchor="middle" font-size="12" '
            f'fill="#ffffff" font-weight="700">{html.escape(state[:10])}</text>'
            f'<text x="{x:.1f}" y="{y + r + 16:.1f}" text-anchor="middle" font-size="11" '
            f'fill="#334155">{count}x</text>'
        )

    defs = """
    <defs>
      <marker id="sm-arrow" markerWidth="9" markerHeight="9" refX="7" refY="3.5" orient="auto">
        <path d="M0,0 L0,7 L8,3.5 z" fill="#64748b"/>
      </marker>
    </defs>
    """
    caption = (
        '<text x="40" y="36" font-size="16" font-weight="700" fill="#111827">'
        'Chord State Machine: most frequent harmonic states and transitions</text>'
        '<text x="40" y="58" font-size="12" fill="#475569">'
        'Node size = frequency. Edge thickness = repeated transition count. Self-loops show repeated measures of the same label.</text>'
    )
    return f'<div class="svg-scroll"><svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img">{defs}{caption}{"".join(edges)}{"".join(nodes)}</svg></div>'


def interval_sign(value: int) -> str:
    if value > 2:
        return "L+"
    if value > 0:
        return "+"
    if value < -2:
        return "L-"
    if value < 0:
        return "-"
    return "0"


def ngrams(items: list[str], size: int) -> set[tuple[str, ...]]:
    if len(items) < size:
        return {tuple(items)} if items else set()
    return {tuple(items[idx:idx + size]) for idx in range(len(items) - size + 1)}


def jaccard(left: set[Any], right: set[Any]) -> float:
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def phrase_group_analysis(
    events: list[Event],
    harmony: list[dict[str, Any]],
    texture: list[dict[str, Any]],
    max_measure: int,
    group_size: int = 8,
) -> dict[str, Any]:
    harmony_lookup = {int(row["measure"]): harmony_text(row) for row in harmony}
    texture_lookup = {int(row["measure"]): row for row in texture}
    top_staff = min((e.staff for e in events if e.pitches), default=0)
    groups: list[dict[str, Any]] = []

    for start in range(1, max_measure + 1, group_size):
        end = min(max_measure, start + group_size - 1)
        group_events = [
            e for e in sorted(events, key=lambda item: (item.start_tick, item.staff, item.voice))
            if start <= e.measure <= end and e.pitches
        ]
        melodic_line = [e.pitches[-1] for e in group_events if e.staff == top_staff]
        intervals = [melodic_line[idx + 1] - melodic_line[idx] for idx in range(len(melodic_line) - 1)]
        contour = [interval_sign(value) for value in intervals]
        harmony_sequence = [harmony_lookup.get(measure, "") for measure in range(start, end + 1)]
        density = [
            int(texture_lookup.get(measure, {}).get("density", 0))
            for measure in range(start, end + 1)
        ]
        ambitus = ""
        if melodic_line:
            ambitus = f"{midi_name(min(melodic_line))}-{midi_name(max(melodic_line))}"
        groups.append({
            "id": f"G{len(groups) + 1}",
            "start": start,
            "end": end,
            "label": f"m{start}-{end}",
            "harmony": harmony_sequence,
            "harmonySummary": " -> ".join(harmony_sequence[:8]),
            "contour": contour,
            "contourSummary": " ".join(contour[:32]),
            "density": density,
            "densitySummary": "-".join(str(item) for item in density),
            "ambitus": ambitus,
            "eventCount": len(group_events),
        })

    pairs: list[dict[str, Any]] = []
    for i, left in enumerate(groups):
        for right in groups[i + 1:]:
            harmony_score = jaccard(ngrams(left["harmony"], 2), ngrams(right["harmony"], 2))
            contour_score = jaccard(ngrams(left["contour"], 4), ngrams(right["contour"], 4))
            density_score = jaccard(
                ngrams([str(value // 4) for value in left["density"]], 2),
                ngrams([str(value // 4) for value in right["density"]], 2),
            )
            score = round((0.45 * harmony_score) + (0.45 * contour_score) + (0.10 * density_score), 3)
            if score >= 0.18:
                relation = "variant"
                if score >= 0.72:
                    relation = "strong recurrence"
                elif score >= 0.45:
                    relation = "close variant"
                pairs.append({
                    "source": left["id"],
                    "target": right["id"],
                    "score": score,
                    "relation": relation,
                    "harmonyScore": round(harmony_score, 3),
                    "contourScore": round(contour_score, 3),
                    "densityScore": round(density_score, 3),
                })

    return {
        "groupSize": group_size,
        "groups": groups,
        "pairs": sorted(pairs, key=lambda item: item["score"], reverse=True),
    }


def phrase_group_rows(phrase_data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for group in phrase_data["groups"]:
        strongest = [
            pair for pair in phrase_data["pairs"]
            if pair["source"] == group["id"] or pair["target"] == group["id"]
        ][:3]
        rows.append({
            "group": group["id"],
            "measures": group["label"],
            "ambitus": group["ambitus"],
            "events": group["eventCount"],
            "harmony": group["harmonySummary"],
            "contour": group["contourSummary"],
            "closest_variants": ", ".join(
                f"{pair['target'] if pair['source'] == group['id'] else pair['source']} ({pair['score']})"
                for pair in strongest
            ),
        })
    return rows


def phrase_group_graph_html(phrase_data: dict[str, Any]) -> str:
    payload = html.escape(json.dumps(phrase_data), quote=False)
    return """
<div class="phrase-controls">
  <label>Similarity threshold
    <input id="phrase-threshold" type="range" min="0.18" max="0.9" step="0.01" value="0.35">
    <span id="phrase-threshold-value">0.35</span>
  </label>
</div>
<div class="phrase-layout">
  <div class="svg-scroll phrase-graph-wrap">
    <svg id="phrase-graph" viewBox="0 0 1180 620" width="1180" height="620" role="img"></svg>
  </div>
  <aside id="phrase-detail" class="phrase-detail">Select a phrase group.</aside>
</div>
<script id="phrase-data" type="application/json">__PHRASE_DATA__</script>
<script>
(function () {
  const data = JSON.parse(document.getElementById("phrase-data").textContent);
  const svg = document.getElementById("phrase-graph");
  const detail = document.getElementById("phrase-detail");
  const slider = document.getElementById("phrase-threshold");
  const sliderValue = document.getElementById("phrase-threshold-value");
  const width = 1180;
  const height = 620;
  const cx = width / 2;
  const cy = height / 2 + 15;
  const radius = 235;
  const ns = "http://www.w3.org/2000/svg";
  const positions = new Map();

  function el(name, attrs, text) {
    const node = document.createElementNS(ns, name);
    Object.entries(attrs || {}).forEach(([key, value]) => node.setAttribute(key, value));
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function clear() {
    while (svg.firstChild) svg.removeChild(svg.firstChild);
  }

  function showDetail(group) {
    detail.innerHTML = `
      <h3>${group.id} ${group.label}</h3>
      <p><strong>Ambitus:</strong> ${group.ambitus || "n/a"}</p>
      <p><strong>Events:</strong> ${group.eventCount}</p>
      <p><strong>Harmony:</strong><br>${group.harmonySummary}</p>
      <p><strong>Contour:</strong><br>${group.contourSummary || "n/a"}</p>
      <p><strong>Density:</strong><br>${group.densitySummary}</p>
    `;
  }

  function draw() {
    clear();
    const threshold = Number(slider.value);
    sliderValue.textContent = threshold.toFixed(2);

    const defs = el("defs");
    const marker = el("marker", {id: "phrase-arrow", markerWidth: "8", markerHeight: "8", refX: "6", refY: "3", orient: "auto"});
    marker.appendChild(el("path", {d: "M0,0 L0,6 L7,3 z", fill: "#64748b"}));
    defs.appendChild(marker);
    svg.appendChild(defs);

    svg.appendChild(el("text", {x: 36, y: 34, "font-size": 16, "font-weight": 700, fill: "#111827"}, "Phrase Group Similarity Graph"));
    svg.appendChild(el("text", {x: 36, y: 56, "font-size": 12, fill: "#475569"}, "Edges connect groups with similar melodic contour, harmonic sequence, and density profile."));

    data.groups.forEach((group, index) => {
      const angle = (2 * Math.PI * index / data.groups.length) - Math.PI / 2;
      positions.set(group.id, {
        x: cx + Math.cos(angle) * radius,
        y: cy + Math.sin(angle) * radius
      });
    });

    data.pairs.filter(pair => pair.score >= threshold).forEach(pair => {
      const a = positions.get(pair.source);
      const b = positions.get(pair.target);
      const width = 1 + pair.score * 8;
      const line = el("line", {
        x1: a.x, y1: a.y, x2: b.x, y2: b.y,
        stroke: pair.score >= 0.72 ? "#be123c" : pair.score >= 0.45 ? "#2563eb" : "#94a3b8",
        "stroke-width": width.toFixed(1),
        opacity: "0.68",
        "marker-end": "url(#phrase-arrow)"
      });
      line.appendChild(el("title", {}, `${pair.source} -> ${pair.target}: ${pair.score} (${pair.relation})`));
      svg.appendChild(line);
    });

    data.groups.forEach((group) => {
      const pos = positions.get(group.id);
      const activePairs = data.pairs.filter(pair => pair.score >= threshold && (pair.source === group.id || pair.target === group.id));
      const r = 20 + Math.min(16, activePairs.length * 2);
      const color = activePairs.some(pair => pair.score >= 0.72) ? "#be123c" : activePairs.some(pair => pair.score >= 0.45) ? "#2563eb" : "#475569";
      const circle = el("circle", {cx: pos.x, cy: pos.y, r, fill: color, opacity: "0.9", tabindex: "0", role: "button"});
      circle.addEventListener("click", () => showDetail(group));
      svg.appendChild(circle);
      svg.appendChild(el("text", {x: pos.x, y: pos.y + 4, "text-anchor": "middle", "font-size": 12, "font-weight": 700, fill: "#fff"}, group.id));
      svg.appendChild(el("text", {x: pos.x, y: pos.y + r + 16, "text-anchor": "middle", "font-size": 11, fill: "#334155"}, group.label));
    });
  }

  slider.addEventListener("input", draw);
  draw();
  if (data.groups.length) showDetail(data.groups[0]);
})();
</script>
""".replace("__PHRASE_DATA__", payload)


def html_table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    head = "".join(f"<th>{html.escape(c)}</th>" for c in columns)
    body = []
    for row in rows:
        body.append("<tr>" + "".join(f"<td>{html.escape(str(row.get(c, '')))}</td>" for c in columns) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def write_report(output: Path, score_name: str, score: dict[str, Any], events: list[Event], ticks_per_quarter: float, live_bpm: float, harmony: list[dict[str, Any]], inferred_key: str, melody: dict[str, Any], texture: list[dict[str, Any]], schenker: list[dict[str, Any]], annotations: list[dict[str, Any]], phrase_data: dict[str, Any]) -> Path:
    max_measure = score.get("numMeasures", len(harmony))
    report = output / "analysis-report.html"
    css = """
    body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:32px;line-height:1.45;color:#1f2937}
    h1,h2{color:#111827} table{border-collapse:collapse;width:100%;margin:12px 0 24px}
    th,td{border:1px solid #d1d5db;padding:6px 8px;text-align:left;vertical-align:top}
    th{background:#f3f4f6}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
    .card{border:1px solid #d1d5db;border-radius:8px;padding:12px;background:#fafafa}
    .svg-scroll{overflow-x:auto;border:1px solid #d1d5db;border-radius:8px;background:#fff;margin:12px 0 28px}
    .note{background:#f8fafc;border-left:4px solid #2563eb;padding:10px 12px;margin:12px 0 18px}
    .phrase-controls{display:flex;gap:16px;align-items:center;margin:10px 0 12px}
    .phrase-controls input{vertical-align:middle;width:260px}
    .phrase-layout{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px;align-items:start}
    .phrase-graph-wrap{margin-top:0}.phrase-detail{border:1px solid #d1d5db;border-radius:8px;padding:12px;background:#fff;position:sticky;top:12px}
    .phrase-detail h3{margin:0 0 8px}.phrase-detail p{margin:8px 0;font-size:13px}
    @media (max-width:900px){.phrase-layout{grid-template-columns:1fr}.phrase-detail{position:static}}
    .live-panel{border:1px solid #cbd5e1;border-radius:8px;background:#fff;padding:14px;margin:12px 0 28px}
    .live-controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:12px}
    .live-controls button{border:1px solid #94a3b8;border-radius:6px;background:#f8fafc;padding:7px 10px;cursor:pointer}
    .live-controls button:hover{background:#e2e8f0}.live-controls input{width:72px}
    .live-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(300px,420px);gap:14px}
    .small{font-size:12px;color:#64748b}.ok{color:#047857;font-weight:700}.warn{color:#b45309;font-weight:700}
    #selected-notes-summary{font-size:13px;margin-bottom:8px}
    .circle-message{font-size:13px;font-weight:700;margin:10px 0 6px}.circle-message.stable{color:#047857}.circle-message.ambiguous{color:#b45309}.circle-message.empty{color:#64748b}
    .circle-summary{font-size:12px;line-height:1.45;color:#334155;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:8px;margin-top:4px}
    .live-debug{margin-top:12px}.live-debug pre{max-height:220px;overflow:auto;background:#0f172a;color:#e2e8f0;border-radius:6px;padding:10px;font-size:11px}
    @media (max-width:900px){.live-grid{grid-template-columns:1fr}}
    code{background:#f3f4f6;padding:1px 4px;border-radius:4px}
    """
    cards = [
        ("Score", score_name),
        ("Measures", score.get("numMeasures", "")),
        ("Staves", len(score.get("staves", []))),
        ("Inferred key", inferred_key),
        ("Melodic ambitus", melody.get("ambitus", "")),
    ]
    card_html = "".join(f"<div class='card'><strong>{html.escape(k)}</strong><br>{html.escape(str(v))}</div>" for k, v in cards)
    motif_rows = melody.get("motifs") or [{"intervals": "No repeated 3-interval cells found", "count": ""}]
    content = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{html.escape(score_name)} - MuseScore Analysis Report</title><style>{css}</style></head>
<body>
<h1>MuseScore Musicological Analysis</h1>
<p><strong>Analyzed score:</strong> {html.escape(score_name)}</p>
<p>Generated {datetime.now().isoformat(timespec='seconds')} from the live MuseScore MCP WebSocket.</p>
<div class="grid">{card_html}</div>
<h2>Annotated Piano Roll</h2>
<div class="note">Colored vertical bands show harmonic regions, teal arcs show broad phrase groupings, and red arcs mark recurring motivic cells in the upper line.</div>
{piano_roll_svg(score, events, harmony, melody, max_measure)}
<h2>Live MuseScore Bridge</h2>
<div class="note">Open this report in a browser while the MuseScore MCP plugin is running. Use the controls to connect, follow playback, or select notes in MuseScore and see the selected pitch set diagram update here.</div>
{live_bridge_html(ticks_per_quarter, max_measure, live_bpm, measure_notes_payload(events, harmony, texture, max_measure))}
<h2>Chord State Machine</h2>
<div class="note">This graph compresses the piece into recurring harmonic states. It is useful for seeing returns, loops, and common transitions, even when the raw Roman numerals need musical cleanup.</div>
{chord_state_machine_svg(harmony, max_measure)}
<h2>Interactive Phrase Group Similarity</h2>
<div class="note">Each node is an 8-measure phrase group. The graph connects groups that share melodic contour, harmonic sequence, and density patterns. Raise the threshold to see only stronger recurrences.</div>
{phrase_group_graph_html(phrase_data)}
<h2>Phrase Group Fingerprints</h2>
{html_table(phrase_group_rows(phrase_data), ["group", "measures", "ambitus", "events", "harmony", "contour", "closest_variants"])}
<h2>Harmony and Roman Numerals</h2>
{html_table(harmony[:max_measure], ["measure", "chord", "roman", "pitches"])}
<h2>Motivic Analysis</h2>
{html_table(motif_rows, ["intervals", "count"])}
<h2>Texture and Register</h2>
{html_table(texture[:max_measure], ["measure", "active_staves", "density", "register"])}
<h2>Schenkerian-Style Heuristic Reduction</h2>
{html_table(schenker[:max_measure], ["measure", "label"])}
<h2>Annotations Prepared</h2>
{html_table(annotations, ["measure", "staff", "kind", "text"])}
<p><strong>Note:</strong> Schenkerian labels are heuristic foreground/middleground prompts, not a substitute for human analytical judgment.</p>
</body></html>"""
    report.write_text(content, encoding="utf-8")
    return report


async def annotate_score(annotations: list[dict[str, Any]]) -> dict[str, Any]:
    return await ws_command("annotateAnalysisBatch", {"annotations": annotations})


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--annotate", action="store_true", help="Write annotations into the open MuseScore score.")
    parser.add_argument("--annotation-limit", type=int, default=0, help="Max measures to annotate. Use 0 for all measures.")
    parser.add_argument("--annotation-start", type=int, default=1, help="First measure to annotate.")
    parser.add_argument("--score-name", help="Explicit score/file name to print in generated reports.")
    parser.add_argument("--live-bpm", type=float, default=120.0, help="Default BPM for the report live tracking clock.")
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    response = await ws_command("getScore")
    score = unwrap_score(response)
    score_name = score_display_name(score, args.score_name)
    events, ticks_per_quarter = normalize_events(score)
    m21_score = build_music21_score(score, events)
    harmony, inferred_key = analyze_harmony(score, events, m21_score)
    melody = analyze_melody(events)
    texture = analyze_texture(score, events)
    schenker = schenkerian_heuristic(events, harmony)
    annotations = make_annotations(harmony, melody, schenker, args.annotation_limit, args.annotation_start)
    phrase_data = phrase_group_analysis(events, harmony, texture, score.get("numMeasures", len(harmony)))
    generated_at = datetime.now().isoformat(timespec="seconds")
    metadata = {
        "score_name": score_name,
        "generated_at": generated_at,
        "source": "live MuseScore MCP WebSocket",
        "output_dir": str(args.output_dir),
        "measures": score.get("numMeasures", ""),
        "staves": len(score.get("staves", [])),
        "events": len(events),
        "ticks_per_quarter": ticks_per_quarter,
        "inferred_key": inferred_key,
        "live_bpm": args.live_bpm,
        "phrase_groups": len(phrase_data["groups"]),
        "phrase_similarity_links": len(phrase_data["pairs"]),
    }

    (args.output_dir / "score.json").write_text(json.dumps(score, indent=2), encoding="utf-8")
    (args.output_dir / "analysis-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    (args.output_dir / "events.json").write_text(json.dumps([e.__dict__ for e in events], indent=2), encoding="utf-8")
    (args.output_dir / "annotations.json").write_text(json.dumps(annotations, indent=2), encoding="utf-8")
    (args.output_dir / "phrase-groups.json").write_text(json.dumps(phrase_data, indent=2), encoding="utf-8")
    report = write_report(args.output_dir, score_name, score, events, ticks_per_quarter, args.live_bpm, harmony, inferred_key, melody, texture, schenker, annotations, phrase_data)

    annotation_result = None
    if args.annotate:
        annotation_result = await annotate_score(annotations)
        (args.output_dir / "annotation-result.json").write_text(json.dumps(annotation_result, indent=2), encoding="utf-8")

    print(f"Report: {report}")
    print(f"Score: {score_name}")
    print(f"Events: {len(events)}")
    print(f"Ticks per quarter: {ticks_per_quarter}")
    print(f"Inferred key: {inferred_key}")
    if annotation_result is not None:
        print(f"Annotation result: {annotation_result}")


if __name__ == "__main__":
    asyncio.run(main())
