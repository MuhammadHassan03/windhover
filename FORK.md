# How Windhover differs from Freefall

Windhover is a fork of [Freefall](https://github.com/walidboulanouar/freefall), taken at commit `67d3757`. The README lists what is different for a user. This page is for people who work on the code.

## Names

What you see says Windhover: the command, the Python package, the client programs, the Windows and Linux packages, and the messages. These still say Freefall, on purpose:

| Kept | Why |
|---|---|
| The Python module `freefall`, the Rust crates `freefall-*`, `FREEFALL_*` variables | Renaming them would touch almost every file, and upstream fixes would stop merging cleanly |
| The protocol file, message names, the client names sent in it, MCP tools `freefall_*` | A Freefall client and a Windhover brain can still talk to each other |
| `~/.freefall`, `~/.config/freefall`, `freefall.toml` | Existing settings, app notes and consent answers keep working |
| `~/.freefall/acting.lock` | **Safety.** Both apps take this one lock before they act, so they can never control the screen at the same time. Do not rename it |
| The Mac app (`Freefall.app`) | It cannot be built or checked without a Mac |

The safety gate treats a typed `windhover run ...` exactly like a typed `freefall run ...`: starting another agent asks first, and starting one with its checks off is refused.

The Windows package has its own upgrade code, so installing one app does not remove the other.

## Taking upstream fixes

```bash
git remote add upstream https://github.com/walidboulanouar/freefall
git remote set-url --push upstream DISABLED
git fetch upstream && git merge upstream/main
```

Expect conflicts in the README, and in message texts. Keep this fork's `FEED_REPO` in `src/freefall/update.py`; a test fails if an upstream address comes back.

## Updates and releases

`update_keys.json` holds no key, so the updater refuses before it makes any request. `FEED_REPO` names this repo, never upstream's. A pushed tag starts nothing, and the release job is off unless the repo variable `WINDHOVER_RELEASES` is `on`. Scorecard, Dependabot and the weekly CodeQL run were removed or made manual. The macOS CI jobs run only when started by hand.

## Pull requests taken from upstream's queue

Credit stays with their authors in the commit history.

- [2728](https://github.com/walidboulanouar/freefall/pull/2728) by ibisrat: Mac capture speed, warm connections
- [2400](https://github.com/walidboulanouar/freefall/pull/2400) by YichengQiao: a refused insert in Windows Background mode plans again with a fresh view
- [187](https://github.com/walidboulanouar/freefall/pull/187) by Giampaolo Casolla: large element lists are ranked and trimmed

## Benchmarks

`BENCHMARKS.md` and `benchmarks/` are upstream's runs on their machine, kept unchanged. To measure this tree offline: `scripts/bench_speed.py`, and `scripts/bench_capture_rate.py` for the same benchmark at a chosen capture rate.

## Left out

**Skipping the safety check for more "harmless" clicks.** Today only typing one plain line into an ordinary text field skips the decision model, because that action is harmless by its kind. A button's name and role are text the app chooses, so a page could call its Send button "Zoom in" and skip the check. There was no way to make that clearly safe.
