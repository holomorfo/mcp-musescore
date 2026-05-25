from typing import Any, Dict

from src.client.websocket_client import MuseScoreClient


def setup_live_tools(mcp, client: MuseScoreClient):
    """Register live playback and selection bridge tools."""

    @mcp.tool()
    async def get_live_position(ticks_per_quarter: float = 480.0):
        """Get the current live playback/selection position from MuseScore."""
        return await client.send_command("getLivePosition", {
            "ticksPerQuarter": ticks_per_quarter,
        })

    @mcp.tool()
    async def start_playback_tracking(
        tick: int = 0,
        bpm: float = 120.0,
        ticks_per_quarter: float = 480.0,
    ):
        """Start approximate playback tracking from a tick position."""
        return await client.send_command("startPlaybackTracking", {
            "tick": tick,
            "bpm": bpm,
            "ticksPerQuarter": ticks_per_quarter,
        })

    @mcp.tool()
    async def stop_playback_tracking(ticks_per_quarter: float = 480.0):
        """Stop approximate playback tracking and return the current tracked position."""
        return await client.send_command("stopPlaybackTracking", {
            "ticksPerQuarter": ticks_per_quarter,
        })

    @mcp.tool()
    async def toggle_musescore_playback(
        bpm: float = 120.0,
        ticks_per_quarter: float = 480.0,
    ):
        """Toggle MuseScore playback and synchronize the live tracking clock."""
        return await client.send_command("togglePlayback", {
            "bpm": bpm,
            "ticksPerQuarter": ticks_per_quarter,
        })

    @mcp.tool()
    async def get_selected_notes(ticks_per_quarter: float = 480.0):
        """Get currently selected notes/ranges from MuseScore for live diagrams."""
        return await client.send_command("getSelectedNotes", {
            "ticksPerQuarter": ticks_per_quarter,
        })
