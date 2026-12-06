# Avishkar content-to-reel generator
## High-level design · Version 3 · 6 December 2026

**User workflow.** Paste or upload the content for this reel. With the project's voice, original art style, providers and budget configured once, the software turns that content into a reviewable vertical MP4 and matching captions. Characters, setting, actions, narration, scene count and duration come from the submitted material. The attached reel provides visual direction: expressive 3D characters, close-up action, short readable captions and portrait framing.

### Content intake and editorial rules

| What Asmith supplies | How the generator handles it |
| --- | --- |
| Finished script (default) | Preserve spoken words and order, names, numbers and supplied CTA. Split text at natural beats for production. Caption line wrapping and cue timing can change. |
| Bullet points or a short brief (select notes mode) | Draft narration from those points and show the source point beside each line. Preserve required terms, figures, qualifications and CTA. Show ambiguities or missing facts in the draft. Let Asmith edit or accept it before generating paid media. |
| Optional preferences | Accept target duration, audience, voice, pronunciations, brand assets and style instructions. A brand logo can appear silently. Include a spoken or written promotional CTA only when the content or explicit options supply it. |
| Only the content | Use the configured defaults and generate the required art, narration and captions. An uploaded character sheet, logo, WAV or clip is an optional override. |

**Example.** If the script is “A new inquiry arrives. The front desk sends a reminder. The client confirms.”, plan an original message mascot appearing, a reminder leaving the desk and a confirmation appearing. Use those exact three sentences as narration. A one-line script may work as one shot. Repeat a character across scenes where the story calls for it. Skin surfaces and ingredient names belong in scenes whose content calls for them.

**Timing rule.** With no target, estimate length from the text and finalize it against synthesized speech. If an explicit duration is too short, show the measured or estimated overrun and offer a longer cut or an editable shorter script. Preserve the supplied script until the author chooses. Omit empty inputs with a clear validation error before any provider call.

### 1 · What the reference actually shows

We inspected frames across the original WhatsApp file. Its container duration is 30.291 seconds, its picture track is 576 × 1024 and it has an audio track. The second upload has a 29.933-second container. The following times are approximate. The sampled captions support the first-person format. The soundtrack, voice accent and lip sync have not been assessed by ear.

| Approximate position | What is visible | What the editor must control |
| --- | --- | --- |
| Opening to about 6 s | A translucent blue salicylic acid character with goggles and a tool on a close-up of a nose | Silhouette, eye line, contact point and readable introductory caption |
| About 6–12 s | A lavender azelaic acid character on a cheek | Different character, shared lighting style and macro scale |
| About 12–18 s | A bright green glycolic acid character guiding a small device across a surface | A single clear action and a stable prop |
| About 18–22 s | A warm-toned, drop-shaped niacinamide character near the brow | Expressive face and short caption phrases |
| About 22–27 s | Several amber ceramide characters working together | Wider composition, readable group action |
| Final seconds | The picture darkens into a creator outro | An original Avishkar or client end card, rendered in post |

**Reusable art direction.** Give the characters a shared material treatment, readable silhouettes and consistent lighting. Choose subjects, props and settings that illustrate the current script. Reuse an original character sheet when that same character reappears. Preserve factual meaning in the images as well as the captions. The reference's ingredients and scene order are used only for the skincare example.

### 2 · Reference-style fixture and production output

The canonical skincare test fixture uses five 5-second slots, a 2-second montage and a 3-second end card to verify an exact 30-second export. Production jobs build a variable-length shot list from the submitted content and its actual narration. Deliver portrait 1080 × 1920, 30 fps H.264/AAC MP4 with burned-in captions and a matching SRT. Frame original art for the final crop, and render text and any supplied logo in the compositor.

| Step | Pilot input | Output and decision |
| --- | --- | --- |
| Art review | System-generated character sheet and start frames, or supplied overrides | Inspect silhouette, material, face, prop, scale and lighting |
| Motion test | One approved frame and one action, e.g. a translucent amber character guides a soft brush along a curved patch | Generate up to two five-second takes within the pilot cap. Reject if the face changes, the tool floats or the crop hides contact |
| Rough cut | Current job’s script, generated narration and scene stills | Check each spoken beat against the submitted content and time the story before ordering motion |
| Final review | Selected takes, narration, captions and any requested CTA | Watch on a phone with sound and again muted. Check copy fidelity, readability and implied claims |

For the technical fixture, a neutral first-person line could be “I'm Amber. Follow my brush across this little patch.” Its motion direction could be “The bristles stay on the curved surface as the character sweeps from left to right.” Live jobs generate both the action and framing from the submitted subject. Save the source, draft, accepted text and their versions.

### 3 · Components and handoffs

```mermaid
flowchart TD
  A["Pasted text or content file"] --> P["Script or notes planner"]
  B["Style guide and optional assets"] --> K["Generate or reuse keyframes"]
  P --> K
  P --> V["Synthesize or import narration"]
  V --> T["Time dialogue and lock edit"]
  K --> T
  T --> W["Shot worker and spend ledger"]
  W --> M["Image-to-video provider"]
  M --> Q["Review each take"]
  Q -->|Replace a take| W
  Q -->|Accept| R["FFmpeg compositor"]
  V --> R
  R --> F["Phone review and export"]
```

**Runtime.** Start with Python 3.12, Pydantic, a CLI, SQLite and local job folders. The single worker reads pasted text or a UTF-8 text/Markdown file. In script mode it locks the input wording before asking Claude for visual directions. In notes mode Claude drafts the narrated lines and maps them to the source points. An image adapter generates original character sheets and shot start frames, a TTS adapter produces narration with timing or alignment, and an image-to-video adapter animates the selected frames. FFmpeg assembles the output. Expose original art, recorded voice and licensed clip imports as optional overrides. Support manual manifest import if Claude API access is pending.

**Operating modes.** A free engineering preview accepts the same content input, uses local procedural scene art and a configured offline voice (or clearly labelled timing audio in CI). Live generation uses configured image, voice and motion providers. Accept the draft and run within an explicit spend cap. If a required live adapter is unavailable, identify it and preserve the plan for resumption. Budget covers planning, generated keyframes, voice and motion. Expressive movement and voiceover are the default. Lip-synced character performance is an optional extension.

**Where it runs.** Each developer clones the same Git repo and runs independent local jobs. The pilot producer runs the one authoritative job store and exports review copies. Keep SQLite and live job directories on a local disk. For simultaneous remote users, add an authenticated FastAPI intake/review service, PostgreSQL with transactional job leases, private object storage and dedicated workers. Move to this deployment after the pilot establishes demand. The RTX 3050 with 6 GB VRAM can be used for editing and preview. The live motion workload runs with the selected provider.

### 4 · Data, failure recovery and cost control

| Record | Minimum fields |
| --- | --- |
| Source and approved script | original text, UTF-8 digest, input mode, source segment IDs, draft and approved lines, optional exact CTA, brand/voice, optional duration and pronunciation notes |
| Character and keyframe | character ID, asset version and digest, art guide, prop, motion constraints, keyframe file, rights status |
| Shot and timeline | shot ID, source segment IDs, character IDs, keyframe ID, motion direction, spoken line IDs, in/out times, caption cues and selected take ID |
| Job and attempt | job ID, revision, stage, input hash, model/settings, attempt ID, provider task ID, reserved and settled cost in integer cents, artifact hash and error class |
| Approval | reviewer, timestamp, revision, manifest or artifact digest, decision and reason |

Each spoken line and scene references one or more source segments. In script mode verify ordered word/punctuation fidelity, allowing only whitespace differences from segmentation. In notes mode require coverage of all marked points, verify protected names, figures and terms, and surface the draft for editorial review. Generate narration and align cues against its audio before paid animation. Key cache entries on content and the exact dependencies for each artifact. A changed caption layout can reuse the existing voice and clips. A changed spoken line needs new audio and timing checks; replan or rerender any dependent performance shots. Every material edit invalidates final approval.

Persist each completed stage and verify artifacts before reuse. Reserve the maximum cost before every paid call under a DB transaction. Include outstanding reservations when checking shot and job limits. For a hard money cap, price every enabled adapter or disable unpriced paid operations. Record gross spend even if API credits cover the invoice. Persist the provider task ID immediately and poll the same task on restart. A timeout between vendor acceptance and recording the ID is an ambiguous charge. Use provider-supported idempotency or reconciliation when available. Otherwise hold the reservation, pause the attempt and let the operator match the charge or explicitly authorize a replacement. Write outputs atomically and bind release approval to the exact render digest. Secrets live outside Git. Logs use IDs and redacted diagnostics.

### 5 · Cost and the strongest objections

Anthropic currently lists $100 in monthly API credits for eligible Max subscribers who claim them into a linked Console organization. The founder should check eligibility, the correct organization, expiry and available balance. Monthly API credits and interactive Claude Code usage have different limits. Each teammate uses their own authorized identity. The production CLI uses a project-scoped API key where available. This budget does not cover an independent motion or voice vendor. [Anthropic billing and eligibility](https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans)

Runway lists Gen-4 Turbo at 5 credits per generated second and $0.01 per credit. At that listed rate, five generated seconds cost $0.25. The table is a planning example in USD. Price the model actually used and account for the vendor's billable clip length. [Runway API pricing](https://docs.dev.runwayml.com/guides/pricing/)

| Scenario | Billed motion | Video-only amount |
| --- | --- | --- |
| One proof shot, two paid takes | 1 × 5 s × 2 | $0.50 |
| Full 30 s edit, two paid takes for each of five slots | 5 × 5 s × 2 | $2.50 |
| Ten such reels | 10 × 50 s | $25.00 |
| Ten reels needing four takes per slot | 10 × 100 s | $50.00 |

Add initial art, voice, any lip-sync, Claude usage, review time, hosting and taxes to get cost per approved reel. Count rejected reels in the numerator. Suggested pilot limit is **$0.50 of motion spend for one proof shot** at this particular rate. Stop if the account price or minimum duration exceeds the cap. For repeat production compare spend and editing time against an artist making the same clip.

| Failure that matters | Acceptance test and response |
| --- | --- |
| Attractive stills turn into warped faces or floating tools | Inspect start, middle and end plus full-speed motion. After two failed takes, simplify the prop action or commission a short rigged clip. |
| A short or unrelated script produces five skincare mascots | Test one single-beat input and one unrelated multi-beat input. Inspect source-to-scene mappings, chosen settings and characters. Reject leaked fixture copy, brand slogans or CTAs. |
| A duration target forces a rewrite | Check the original text, synthesized audio duration and requested seconds together. Offer an explicit edit or a longer cut when the audio will not fit. |
| A skin transformation implies an unapproved benefit | Review both copy and visuals for each scene. Replace a dramatic before/after with a neutral visual metaphor. |
| Repeated inference costs more than reusable animation | For a recurring series, price a small rigged mascot library with reusable gestures against actual cost per approved shot. |
| A green CI build can hide poor creative quality | CI checks contracts, timing and encoding. Founder or delegated creative reviewer signs off on the real five-second shot and first finished reel. |
| A personal repo makes one person the sole administrator | Asmith owns access, offboarding and backups. Keep company credentials and commercial media in company-controlled stores. Document a future transfer route if ownership changes. |

### 6 · Delivery milestones and GitHub

**Target:** private personal repo `asmithprabhav-commits/avishkar-reel-automation`. Asmith is the sole owner. Invite Utkarsh (`utkraa9`) and Srijan (`Srijan779`) as collaborators. A pending invitation needs acceptance before the teammate can work in the repo. Use a feature branch and one teammate's review per pull request. On personal GitHub Pro, private repositories support branch protection. On personal Free, use the same review convention by agreement. [Personal repo permissions](https://docs.github.com/en/account-and-profile/reference/permission-levels-for-a-personal-account-repository) · [Branch protection availability](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)

| Owner (proposed work split) | Branch | First deliverable |
| --- | --- | --- |
| Asmith | `feat/job-pipeline` | Shared schema, CLI, persisted attempts, budgets, recovery and integration |
| Utkarsh | `feat/character-motion` | Generate or reuse original script-specific keyframes, integrate motion and produce one proof shot |
| Srijan | `feat/audio-render` | Content-driven voice synthesis, timed captions, FFmpeg render and technical QC |

**Order of work.** Implement intake and script fidelity first. Render a one-line input and a multi-beat input with local fixtures. Add generated keyframes, TTS and motion, then test one live five-second shot under an approved budget. Pilot three different scripts and record hands-on minutes, spend per approved reel, first-pass approval and failure reasons.

**Release checks.** First verify input coverage, narration fidelity, variable shot planning, cue timing and encoding. Then test a different topic, too-short duration, source edits, restart, duplicate submissions, stale approval and cap exhaustion. Assess production quality on a live render with sound and again muted.

**Provider references.** [Runway API getting started](https://docs.dev.runwayml.com/guides/using-the-api/) · [Claude Code quickstart](https://code.claude.com/docs/en/quickstart) · [GitHub repository creation](https://cli.github.com/manual/gh_repo_create) · [Collaborator invitations](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/repository-access-and-collaboration/inviting-collaborators-to-a-personal-repository)

### 7 · Implementation status (repository, 6 December 2026)

This section keeps the HLD consistent with what is built in `reelgen/`.

| HLD element | Implementation | Status |
| --- | --- | --- |
| Pasted text or UTF-8 .txt/.md, script (default) or notes mode | `reelgen/intake.py`, `python -m reelgen generate` | Built, tested |
| Script fidelity (ordered words/punctuation, whitespace-only changes) | `reelgen/fidelity.py` | Built, tested |
| Notes draft with source mapping, edit and accept | `planner.offline_draft`, Claude drafter, `draft show/edit/accept` | Offline built + tested; Claude drafter untested live |
| Variable scene plan from content | `OfflinePlanner` (free), `ClaudePlanner` (live), `--plan-file` manual import | Offline tested; Claude untested live |
| Keyframes: procedural / Runway gen4_image / supplied | `art.py`, `providers/live.py`, `revise keyframe` | Procedural tested; Runway untested live |
| Narration: timing audio / Windows SAPI / ElevenLabs with timestamps / imported WAV+SRT | `voice.py`, `providers/live.py` | Timing tested; SAPI, ElevenLabs untested in CI |
| Motion: Runway gen4_turbo, licensed clip import | `providers/live.py`, `revise scene` | Protocol tested with fakes; Runway untested live |
| Timing from measured audio; target too short -> estimate + choices | `timeline.py` | Built, tested |
| SQLite store, migrations, ledger, attempts, approvals | `store.py`, `budget.py`, `paid.py` | Built, tested |
| FFmpeg compose 1080x1920 30 fps H.264/yuv420p AAC + SRT, bundled OFL font | `compose.py`, `assets/fonts` | Built, tested |
| Approval bound to render bytes; export gate | `pipeline.review/export` | Built, tested |
| Dashboard, automatic publishing | — | Out of scope for this release |

The canonical skincare fixture is only used by `reelgen demo`. Live jobs never include fixture copy.
