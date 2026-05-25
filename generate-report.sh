#!/usr/bin/env bash
# Generate an analysis report for the score currently open in MuseScore.
# MuseScore must be open with the MCP WebSocket plugin running on port 8765.
#
# Usage:
#   ./generate-report.sh "Score Name" [BPM]
#
# Examples:
#   ./generate-report.sh "Well Tempered Clavier 1" 72
#   ./generate-report.sh "Fur Elise"          # defaults to 120 BPM
#   ./generate-report.sh                      # prompts for name and BPM

set -e
cd "$(dirname "$0")"

# --- args or interactive prompts ---
SCORE_NAME="${1:-}"
BPM="${2:-}"

if [[ -z "$SCORE_NAME" ]]; then
  read -rp "Score name: " SCORE_NAME
fi
if [[ -z "$SCORE_NAME" ]]; then
  echo "Error: score name is required." >&2
  exit 1
fi

if [[ -z "$BPM" ]]; then
  read -rp "BPM [120]: " BPM
  BPM="${BPM:-120}"
fi

# --- derive output directory from score name ---
SLUG="$(echo "$SCORE_NAME" | tr '[:upper:]' '[:lower:]' | tr ' ' '-' | tr -cd 'a-z0-9-')"
OUTPUT_DIR="output/${SLUG}"

echo ""
echo "Score : $SCORE_NAME"
echo "BPM   : $BPM"
echo "Output: $OUTPUT_DIR"
echo ""

# --- run ---
.venv/bin/python analyze_musescore_score.py \
  --output-dir "$OUTPUT_DIR" \
  --score-name "$SCORE_NAME" \
  --live-bpm "$BPM"

HTML_PATH="$(pwd)/${OUTPUT_DIR}/analysis-report.html"
echo ""
echo "Open in browser:"
echo "  file://${HTML_PATH}"
echo ""

# auto-open on macOS
if command -v open &>/dev/null; then
  open "$HTML_PATH"
fi
