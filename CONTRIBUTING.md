# Contributing

Thanks for helping build the Avishkar Video Generator. Setup steps are in [README.md](README.md).

## Workflow

1. Start from an up-to-date `main`:
   ```powershell
   git checkout main; git pull
   git checkout -b feat/<short-topic>
   ```
2. Make your change. Keep each pull request to one idea.
3. Run the same checks CI runs before you push:
   ```powershell
   ruff check reelgen tests
   python -m pytest -q -o pythonpath=tests
   python -m reelgen demo --out runs/demo     # must still be 30.000 s
   ```
4. Push and open a pull request:
   ```powershell
   git push -u origin feat/<short-topic>
   gh pr create --fill
   ```
5. `main` is protected. A pull request merges only after the `test` check passes and the code owner (@asmithprabhav-commits) approves it.

## Rules

- **No secrets in Git.** Keys go in `.env` (ignored). Never paste keys in issues, PRs or chat.
- **No paid API calls in tests or CI.** Use the offline providers or the counted fakes in `reelgen/providers/fakes.py`. A live run needs the owner's explicit spend cap, and the PR should state the cap and actual spend.
- **No media in Git.** Renders, reference reels and recordings stay in ignored folders (`runs/`, `reference/`).
- **Keep the editorial rules.** Script mode must keep the author's exact words. Don't add claims, figures or calls to action the author didn't supply.

## Branches

| Area | Branch |
| --- | --- |
| Job pipeline, budgets, recovery | `feat/job-pipeline` |
| Characters, keyframes, motion | `feat/character-motion` |
| Voice, captions, FFmpeg render | `feat/audio-render` |
