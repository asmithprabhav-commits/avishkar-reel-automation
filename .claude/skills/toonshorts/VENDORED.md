# Vendored copy of toonshorts

- Source: https://github.com/sannatkrdev-art/toonshorts-skill
- Commit: `7d6d0cf9154a4eb5a5037a30d80e40e0e0557886` ("Add 17th style: 3D roundfolk"), copied 2026-12-08
- Licence: MIT, Copyright (c) 2026 Sannat Kumar. See `LICENSE` in this folder. Keep it with the files.
- Left out: `assets/demo.gif` (5.8 MB, only shown in the upstream README). Everything else is unchanged.

## Why it is here

Claude Code loads project skills from `.claude/skills/`, so anyone working in this repo can ask for a hand-built
animated Short in one of the 17 styles ("Animate this in the paper cutout style: ..."). The skill renders with
Node 18+, headless Chrome and ffmpeg; run `scripts/setup.sh` from Git Bash first. It was built and tested on
macOS; on Windows, use Git Bash or WSL.

The reel generator (`reelgen`) uses the same 17 style slugs for its **Style** menu (`reelgen/styles.py`): free
previews draw an offline version of the style (`reelgen/looks.py`), and live renders pass the style to the
planner and image model as art direction. A test checks that every style in that menu still has its guide in
`references/styles/<slug>.md` here.

## Updating

```bash
git clone https://github.com/sannatkrdev-art/toonshorts-skill.git /tmp/toonshorts
rsync -a --delete --exclude .git --exclude assets/demo.gif --exclude VENDORED.md /tmp/toonshorts/ .claude/skills/toonshorts/
```

Then update the commit above, and add any new style to `reelgen/styles.py` and `reelgen/looks.py`.
