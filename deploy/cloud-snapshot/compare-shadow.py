"""Compare the cloud's shadow drafts with what the Mac actually published.

Downloads the radio-tick artifacts (private repo, kept 14 days) and, for each one,
finds the Mac's edition of the same show and day in the live database (read-only).
Prints counts only: track overlap, size, warnings, timings. No song names.

Run: RADIO_GITHUB_REPO=owner/name .venv/bin/python deploy/cloud-snapshot/compare-shadow.py
"""

import json
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path

REPO = os.environ.get("RADIO_GITHUB_REPO", "")  # "owner/name" of your private copy
DB = Path.home() / "Library/Application Support/apple-music-radio/radio.sqlite3"


def main():
    if not REPO:
        raise SystemExit("set RADIO_GITHUB_REPO=owner/name (your private copy)")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["gh", "run", "download", "-R", REPO, "-p", "shadow-*", "-D", tmp],
                       check=False, capture_output=True)
        db = sqlite3.connect("file:" + str(DB).replace(" ", "%20") + "?mode=ro", uri=True)
        for folder in sorted(Path(tmp).iterdir()):
            _, theme, day = folder.name.split("-", 2)
            r = json.loads((folder / "shadow-result.json").read_text() or "{}")
            row = db.execute(
                "SELECT id, track_ids FROM editions WHERE theme=? AND edition_date=? "
                "AND origin != 'shadow' AND status IN ('published','ready','trial') "
                "ORDER BY id DESC LIMIT 1", (theme, day)).fetchone()
            cloud = set(map(str, r.get("track_ids") or []))
            mac = set(map(str, json.loads(row[1]))) if row else set()
            run = r.get("run") or {}
            print(f"{day} {theme:8} cloud={r.get('status')}/{len(cloud)}首 "
                  f"mac={'#'+str(row[0]) if row else '无'}/{len(mac)}首 "
                  f"重合={len(cloud & mac)} 简报={run.get('brief_chars')} "
                  f"用时={run.get('seconds')}s 提醒={run.get('warnings')}")


if __name__ == "__main__":
    main()
