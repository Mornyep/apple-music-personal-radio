"""Real stdio handshake in isolated state; no login or Music.app commands."""

import asyncio
import os
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    with tempfile.TemporaryDirectory(prefix="music-assistant-handshake-") as state:
        env = dict(os.environ)
        # Isolate even when the caller has an existing upstream installation.
        for key in list(env):
            if key.startswith(("APPLEMUSIC_", "APPLE_MUSIC_")):
                del env[key]
        env.update(
            APPLEMUSIC_MCP_HOME=state, APPLEMUSIC_NO_KEYRING="1", APPLE_MUSIC_ENABLE_WRITES="false"
        )
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "applemusic_mcp.safe_server"], env=env
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                assert names == {
                    "music_capabilities",
                    "music_library",
                    "music_catalog",
                    "music_discover",
                    "music_playlists",
                    "music_insights",
                    "music_feedback",
                    "radio_editions",
                    "radio_focus",
                    "radio_control",
                    "radio_scene",
                    "radio_scene_create",
                    "radio_review",
                    "music_plan_playlist",
                    "music_apply_playlist",
                    "music_playlist_result",
                    "music_playback",
                }, names
                result = await session.call_tool("music_capabilities", {})
                assert not result.isError
                import json

                content = json.loads(result.content[0].text)
                assert content["writes_enabled"] is False
                assert content["live_account_verified"] is False
                rejected = await session.call_tool("music_library", {"action": "remove"})
                assert rejected.isError
                prompts = await session.list_prompts()
                assert "curate_music" in {p.name for p in prompts.prompts}
                print(
                    "PASS: stdio initialize, 17 bounded tools, read-only config, "
                    "schema rejection, prompt"
                )


if __name__ == "__main__":
    asyncio.run(main())
