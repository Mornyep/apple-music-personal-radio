# Sources and attribution

This derivative retains the MIT license and Eric Pheterson's copyright in LICENSE.
The upstream package identity is retained for compatibility. The safe entry point is apple-music-assistant.

Base: https://github.com/epheterson/applemusic-mcp
Commit: ca94ca2630cfd721ecf3ff008637c84ae60b0ea0 (version 0.20.1).

Design references inspected without copying implementation:

- https://github.com/Zheng-Kun/apple-music-mcp — preview/apply and audit design; inspected commit ed9a68cf0a6b241c47b63a2850900ab63f2363ec.
- https://github.com/Pallas-Labs/apple-music-mcp — bounded tools and read-only defaults.
- https://github.com/Rainlxyl/netease-music-mcp-safe — curation, idempotency, honest partial outcomes.

Apple API reference checked on 2026-09-27:
https://developer.apple.com/documentation/applemusicapi/create-a-new-library-playlist

Not affiliated with or endorsed by Apple or the reference authors.

## Extraction note (2026-11-10)

This tree was extracted from the local `apple-music-assistant` working copy: the upstream
commit above, plus the safe curation layer (`curation.py`, `curation_api.py`,
`safe_server.py`, their tests, `tests/test_test_isolation.py`, `scripts/check_assistant.py`)
and the two test-isolation changes in `tests/conftest.py`. The companion-app, audio and
backend modules of that working copy were intentionally left behind, so the notices that
applied only to them (MLX Audio, MOSS-Music, AudioCap, Pillow) are not repeated here.

## Radio layer

The radio (`src/applemusic_mcp/radio/`, `deploy/`, `experiments/cover_lab/`) was written for this
fork and is released under the same MIT license. Weather data comes from Open-Meteo at run time;
none is bundled.
