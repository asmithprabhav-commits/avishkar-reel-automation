# Avishkar Video Generator (`reelgen`)

Paste the words for a reel (or point at a UTF-8 `.txt`/`.md` file) and get a vertical 1080×1920 MP4 with burned-in captions, a matching SRT, and a manifest. The content decides the story: the characters, props, settings, number of scenes and length all come from what you submit. Design: [docs/Avishkar_Reel_Automation_HLD.md](docs/Avishkar_Reel_Automation_HLD.md).

* **Script mode (default):** your exact words and order are kept, including names, figures and any CTA. No intro or outro is added.
* **Notes mode:** the tool drafts narration from your bullet points, shows which point each line came from, and waits for you to edit or accept it.
* **Website:** `python -m reelgen serve` opens the Avishkar Video Generator website (Studio, Generated videos, Styles, Settings) with a backend job queue. See [The website](#the-website).
* **Claude without API keys:** the generator reaches Claude through your Claude Code login (`claude -p`), so planning, drafting and Claude Studio make no per-call API charges. The model ID is one setting. See [Claude connection and costs](#claude-connection-and-costs).
* **Preview (free):** offline procedural art plus timing audio (soft tones, not speech), the free Windows voice or the local Kokoro voice. Every preview is labelled in the picture and in its manifest.
* **Live (paid):** Claude plans the scenes, Runway generates the art and motion, and ElevenLabs reads the narration. Live renders only run within a spend cap you authorise.
* **Styles:** render in the Avishkar mascot style or one of 17 animation styles from [toonshorts](https://github.com/sannatkrdev-art/toonshorts-skill): pop art, pencil, clay, paper cutout, watercolour, lo-fi anime, X-ray and more. See [Art styles](#art-styles).

## Setup (Windows 11, PowerShell)

```powershell
winget install Python.Python.3.12
winget install Gyan.FFmpeg            # open a NEW terminal afterwards so PATH refreshes
git clone https://github.com/asmithprabhav-commits/avishkar-reel-automation.git
cd avishkar-reel-automation
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt -r requirements-live.txt
python -m pip install --no-deps -e .
python -m reelgen doctor
```

Exact versions of every package, including transitive ones, are listed in `requirements.lock`. The job store defaults to `%LOCALAPPDATA%\reelgen\reelgen.db`, which is on a local disk. Do not move it into OneDrive. You can override the location with `--store` or `REELGEN_STORE`.

## The website

```powershell
python -m reelgen serve            # open http://127.0.0.1:8765 (this computer only; Ctrl+C to stop)
```

**Avishkar Video Generator** is a local website with a backend. Its look follows avishkar.app (fonts bundled, nothing loaded from the internet).

| Page | What it does |
| --- | --- |
| **Home** | What the generator does, the two engines and the 18 styles. |
| **Studio** | Write or drop in a script (or bullet notes), pick a **Style** from the drop-down (with a preview picture), a voice, a mode and an optional length, then choose the engine, the **Claude model** and the **effort**, and press **Generate**. Progress is live; the reel plays in a phone frame with Download MP4, Captions (SRT), Accept draft and Approve video. |
| **Generated videos** | Every finished video as a playable preview with its description and a **Save to Google Drive** button. Nothing is copied anywhere until you press it. Set the Drive for desktop folder in Settings. |
| **Styles** | All 18 styles with what each looks like and suits. **Use this style** opens the Studio with it selected. |
| **Settings** | The Claude connection (Claude Code login or off), the **Claude model ID**, a **Test connection** button, the Claude Studio engine checklist with an **Install** button, and Studio defaults. |

Two engines:

* **Quick preview** (about a minute): Claude plans the scenes (characters, props, settings) and the generator draws and animates them on this computer in the chosen style. If Claude is unavailable it plans offline and says so in the reviewer notes.
* **Claude Studio** (10 to 30 minutes): Claude Code writes the whole animation in code in the real style (from the toonshorts kit), timed to your voice-over. The generator then renders it with Chrome or Edge and adds the voice and captions. It needs Node.js 18+, Chrome or Edge, FFmpeg, and the animation packages; Settings shows what is missing and installs the packages. Each job's Claude workspace is kept in `<job>\studio\` for review.

The backend renders one video at a time in a queue, so you can start several and leave the page. The website talks to it through a local REST API under `/api/v1` (jobs, settings, styles, engine status). Jobs created from the website go in `runs\web\`; settings are saved beside the job store (`settings.json`). If the player's speaker icon is grey, open the page in Edge or Chrome. The website never makes paid API calls: live (paid) renders stay on the command line with `--cap-cents`.

## Claude connection and costs

The generator runs Claude Code in print mode (`claude -p`) with the account Claude Code is logged in to. It finds the `claude` program on PATH, in the native installer's folder, in npm, or inside the VS Code / Cursor extension; you can also set its path in Settings.

* **Changing the model:** type a new model ID in **Settings → Claude model ID** (for example `claude-sonnet-5-5`) and press Save, or set `claude_model` in `reelgen.toml` for the command line. The next video uses it. **Test connection** sends a one-word request to prove the login and the model work.
* **Costs:** with Claude Code logged in to a Claude subscription, there are no per-call charges: planning and drafting use a little of the plan's usage, and one Claude Studio video uses a noticeable share (a whole Claude Code session; more with Opus). If Claude Code is logged in with an API key or a Console account instead, those calls are billed per token. Quick previews with Claude turned off cost nothing and need no internet.
* **Command line:** `planner = "claude-code"` in `reelgen.toml` makes CLI previews and renders plan with the same login. `planner = "claude"` keeps the paid API path (`ANTHROPIC_API_KEY`, within `--cap-cents`).

## Local voice (free, offline, commercial use allowed)

Kokoro-82M is an Apache-2.0 neural text-to-speech model. It runs on your PC with no account or API key, and the text never leaves the machine.

```powershell
python -m pip install -r requirements-voice.txt
$d = "$env:LOCALAPPDATA\reelgen\models"; New-Item -ItemType Directory -Force $d
$b = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
Invoke-WebRequest "$b/kokoro-v1.0.int8.onnx" -OutFile "$d\kokoro-v1.0.int8.onnx"
Invoke-WebRequest "$b/voices-v1.0.bin" -OutFile "$d\voices-v1.0.bin"
```

Then set `voice = "kokoro"` and `kokoro_voice = "af_heart"` in `reelgen.toml`. Other voices to try: `af_bella`, `af_nicole`, `am_michael`, `am_adam`, `bf_emma`, `bm_george`. Previews and live renders then speak with this voice. None of the voices has an Indian-English accent.

## Everyday use

```powershell
# Paste a script (the default mode) and render a free preview
python -m reelgen generate --text "A new inquiry arrives. The client confirms." --mode script --preview --out runs/inquiry

# Use a content file (paths with spaces are fine when quoted)
python -m reelgen generate --content-file "my-content.txt" --mode notes --preview --out runs/notes

# Notes mode: view the draft, edit it, then accept it
python -m reelgen draft show runs/notes
python -m reelgen draft edit runs/notes --lines-file edited.txt     # each line: [S1,S2] Spoken sentence.
python -m reelgen draft accept runs/notes --revision 2

# Optional: a target length. If the words cannot fit, nothing is cut; you get an estimate and two choices.
python -m reelgen generate --text "..." --target-seconds 20 --out runs/short

# Optional: an art style (list them with: python -m reelgen styles)
python -m reelgen generate --text "..." --style papercut --preview --out runs/papercut
```

Outputs go to `<out>\preview\` (or `<out>\live\`): `reel.mp4`, `reel.srt`, `manifest.json` and `contact_sheet.png`. The draft table is in `<out>\draft.md`. Anywhere a job ID is expected, you can give the job ID, a unique prefix of it, or its `--out` folder.

## Art styles

Each job has one style. You choose it with the **Style** menu in the website's Studio or `--style SLUG` on `generate`. `python -m reelgen styles` lists them all. The style is saved with the job, recorded in `manifest.json`, and shown on the preview label.

| Group | Styles (slug) |
| --- | --- |
| Default | Avishkar mascots (`avishkar`) |
| Flat and graphic | Pop art / comic (`popart`), Stick figure (`stick`), Kinetic type (`type`), Collage (`collage`), Cel-shaded anime (`cel`) |
| Drawn and painted | Pencil (`pencil`), Old ink cartoon (`ink`), Watercolour (`watercolour`), Oil paint (`oilpaint`) |
| Craft, toy and 3D | Clay (`clay`), Paper cutout (`papercut`), Toy bricks (`bricks`), Miniature town (`minitown`), 3D roundfolk (`roundfolk`) |
| Mood and tech | Retro anime lo-fi (`lofi`), X-ray scan (`xray`), ASCII terminal (`ascii`) |

* **Previews** draw a free, offline version of the style's signature with Pillow (`reelgen/looks.py`): halftone and thick outlines for pop art, graphite hatching for pencil, studs for toy bricks, and so on. The characters still blink and talk. These are quick approximations, not the hand-built films.
* **Live renders** send the style's art direction (`reelgen/styles.py`) to the Claude planner and the Runway image model in place of `[style] art_direction`.
* **Claude Studio** (website) builds the real style in code with Claude Code: see [The website](#the-website).
* **Hand-built films:** the full [toonshorts](https://github.com/sannatkrdev-art/toonshorts-skill) Claude Code skill is vendored in `.claude/skills/toonshorts/`. In Claude Code, in this repo, ask for example *"Animate this in the paper cutout style: ..."*. It writes a film in code and renders it with Node 18+, headless Chrome and ffmpeg (run `.claude/skills/toonshorts/scripts/setup.sh` in Git Bash first). Provenance and update steps: `.claude/skills/toonshorts/VENDORED.md`.

## From preview to a live render of the same revision

You don't retype anything. The job remembers its accepted revision.

```powershell
Copy-Item reelgen.example.toml reelgen.toml    # set providers: claude / runway / elevenlabs (+ voice id, prices)
Copy-Item .env.example .env                    # add ANTHROPIC_API_KEY, RUNWAYML_API_SECRET, ELEVENLABS_API_KEY
python -m reelgen doctor                       # shows each live adapter as configured or UNCONFIGURED
python -m reelgen estimate runs/inquiry --live                     # dry run: no vendor calls
python -m reelgen render runs/inquiry --live --revision 1 --cap-cents 300
python -m reelgen review --checklist
python -m reelgen review runs/inquiry --approve --reviewer Asmith
python -m reelgen export runs/inquiry --to exports/inquiry
```

`--cap-cents` is the most the job may spend, in US cents. Every paid call reserves its maximum price first, and the reservation counts against the cap until the call settles. Prices that aren't configured are refused, not guessed.

## Revisions, reviews and spend

| Command | What it does |
| --- | --- |
| `revise caption JOB --cue 3 --text "new\nwrap"` | Changes caption wrapping (the words must match the narration). Only the final composite is re-rendered. |
| `revise caption-style JOB --font-size 72 --y 0.68` | Changes caption layout. Clips and voice are reused. |
| `revise keyframe JOB --scene SC2 --image art.png` | Supplies your own art for one scene. Only that scene's motion is regenerated. |
| `revise scene JOB --scene SC2 --regenerate` or `--clip c.mp4 --license "..."` | Generates a new motion take for one scene, or swaps in a licensed clip. |
| `review JOB --approve/--reject --reviewer NAME` | Records your decision against the exact bytes of the current render. Any later edit revokes it. |
| `export JOB --to DIR` | Copies the render out. Refused unless the current render is approved. |
| `spend [JOB]` | Shows estimated, reserved, held (ambiguous) and settled amounts separately. |
| `reconcile JOB --attempt A --task-id/--charged-cents/--not-charged/--authorize-replacement` | Resolves a call that may have been charged but never returned a task ID. |
| `inspect [JOB] [--all]` | Shows revisions, renders, approvals, attempts and overrides. |

Optional overrides on `generate`: `--keyframe SC1=art.png`, `--clip SC1=c.mp4 --clip-license`, `--narration-wav v.wav [--narration-srt lines.srt]`, `--bed-audio m.mp3 --bed-license`, `--logo logo.png`, `--cta "..."`, `--end-card`, `--plan-file plan.json`.

## Demo and tests (offline, no charges)

```powershell
python -m reelgen demo --out runs/demo          # canonical 30.000 s skincare fixture + spend_report.json (0 charges)
ruff check reelgen tests
python -m pytest -q -o pythonpath=tests         # contracts + Pass A renders + Pass B paid-protocol fakes
```

CI (`.github/workflows/ci.yml`, check name `ci / test`) runs the same steps with read-only permissions and no secrets.

## Team workflow

```powershell
git checkout main; git pull
git checkout -b feat/<topic>
# ...change, then run ruff, pytest and the demo...
git push -u origin feat/<topic>
gh pr create --fill          # one teammate's review is required before merge
```

| Owner | Branch | First task |
| --- | --- | --- |
| Asmith | `feat/job-pipeline` | Run one live proof under a $0.50 motion cap. Decide on branch protection (needs GitHub Pro for private repos). |
| Utkarsh (`utkraa9`) | `feat/character-motion` | Run `providers/live.py` RunwayImage/RunwayVideo against one approved keyframe. Check the face, prop contact and crop. |
| Srijan (`Srijan779`) | `feat/audio-render` | Connect ElevenLabs with timestamps and the project voice. Check caption timing on a phone with sound and again muted. |

## Licences

The caption font is Lilita One (SIL Open Font License 1.1). The licence is in `reelgen/assets/fonts/LilitaOne-OFL.txt`. The vendored toonshorts skill is MIT-licensed (Copyright (c) 2026 Sannat Kumar); its licence is in `.claude/skills/toonshorts/LICENSE`. Fixture copy is original synthetic text. Reference reels, downloaded media and paid renders are git-ignored and must not be committed.
