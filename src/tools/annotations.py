"""Analysis annotation tools for MuseScore MCP."""

from typing import Any, Dict, List, Optional

from ..client import MuseScoreClient


def setup_annotation_tools(mcp, client: MuseScoreClient):
    """Setup tools for writing analysis annotations into the open score."""

    @mcp.tool()
    async def add_staff_text(measure: int, text: str, staff: int = 0):
        """Add staff text at the beginning of a measure.

        Args:
            measure: 1-based measure number.
            text: Text to add.
            staff: 0-based staff index.
        """
        return await client.send_command("addStaffText", {
            "measure": measure,
            "staff": staff,
            "text": text,
        })

    @mcp.tool()
    async def add_system_text(measure: int, text: str):
        """Add system-level analysis text at the beginning of a measure.

        Falls back to staff text on staff 0 when system text is unavailable.
        """
        return await client.send_command("addSystemText", {
            "measure": measure,
            "text": text,
        })

    @mcp.tool()
    async def annotate_analysis_batch(annotations: List[Dict[str, Any]]):
        """Add multiple analysis annotations.

        Each annotation accepts:
            measure: 1-based measure number.
            text: Text to add.
            staff: Optional 0-based staff index, default 0.
            kind: Optional "staff" or "system", default "staff".
        """
        return await client.send_command("annotateAnalysisBatch", {
            "annotations": annotations,
        })

    @mcp.tool()
    async def add_analysis_lyrics(lyrics: List[str], verse: int = 3):
        """Add analysis labels as lyrics from the current cursor position.

        Args:
            lyrics: Labels to add under consecutive notes.
            verse: 0-based lyric verse. Defaults to 3 to avoid normal lyrics.
        """
        return await client.send_command("addLyrics", {
            "lyrics": lyrics,
            "verse": verse,
        })
