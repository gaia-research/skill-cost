# Handoff: guarded runtime auto-refresh with operator-only override (skill-cost)

Follow-up to #17 (refresh guard, merged). Refs gaia-research/skill-cost#16 and gaia-research/gaia-skill-tree#2668.

## Founder ruling (skill-cost #17, 2026-12-06)
"Proceed with the pricing refresh guard. Routine daily pricing updates stay autonomous; no PRs required for routine bot commits; canary model ids maintained through normal maintenance. (A separate follow-up PR will add guarded runtime auto-refresh with an explicit operator override; the bot must never bypass its own guard. Do not put that into #17.) Do not redesign the pricing system."

## What changed
- `cost.py`
  - The silent 7-day runtime refresh (`_load_catalog`) now calls `refresh_prices(guard=True, require_baseline=True)`. A guard rejection raises the new `PriceRefreshRejected(ValueError)`; the loader keeps the last usable `prices.json`, never writes the rejected catalog, prints one stderr line (reason, `_meta.fetched_at`, age in days, how to override by hand) and attaches the facts to the loaded catalog as `_refreshRejected`.
  - `--json` output carries it as `prices.refresh_rejected`; `--run-report` output as `prices.refreshRejected` (both `null` when nothing was rejected).
  - New `--accept-price-changes`. `check_refresh_delta(..., accept_changes=True)` waives only the >10x rate-shift check (and returns what it waived; `refresh_prices` prints it to stderr). Canary-family loss and a positive rate going to missing/zero stay rejected. Honoured only by `--refresh-prices` on the CLI; using it without `--refresh-prices` is a usage error (exit 2). The runtime path never passes it, and there is no environment-variable form.
  - `--run-report --refresh-prices` was an explicit but unguarded refresh path left by #17; it is now guarded and honours the override like the plain explicit refresh.
  - #17 review nit (unreadable `prices.json`): the guard no longer silently falls back to an empty old catalog. The runtime refresh refuses to replace a catalog that exists but cannot be read (reported, not written; the canary-checked fetched catalog is used in memory only). An explicit `--refresh-prices` still repairs it, on the canary check alone, and prints that fact. A missing `prices.json` is treated as a first install: canary-checked, written, as before.
  - The last-resort fetch (no usable cache) is now canary-checked too.
- `test_price_refresh.py`: 14 offline tests (rejected runtime refresh keeps the file and reports staleness; normal runtime refresh still updates; runtime never passes the override; no env route; usage error; explicit rejection hint; explicit override accepts and says so; override waives only the shift check; run-report guarded and override-capable; unreadable-catalog runtime and explicit paths; no-catalog fetch canary-checked; JSON field; workflow pin). The workflow pin reads `.github/workflows/refresh-prices.yml`, asserts it still runs `cost.py --refresh-prices`, and asserts no `accept-price-changes` in it.
- `test_cost.py`: the run-report refresh fixture now carries one model per canary family, since that path is guarded.
- `SKILL.md`, `README.md`: guard, staleness line, JSON fields and override documented briefly.
- Not touched: `prices.json`, price lookup/matching (open PR #15), the workflow file (autonomous commit/push and the 3.8 CI matrix included).

## Verification
- `python3 -m unittest discover`: 192 tests OK (178 before).
- The new tests with `cost.py` stashed back to `origin/main`: FAILED (failures=6, errors=8) in `test_price_refresh`.
- Mutation check: adding `--accept-price-changes` to the workflow step makes the pin test fail.
- `ast.parse(feature_version=(3, 8))` on the three changed Python files passes (no 3.8 interpreter available here; the CI matrix covers it).

## Real usage
Copied `cost.py` and the real `prices.json` into a scratch dir, doctored its `_meta.fetched_at` and mtime to 12 days old, and served a local catalog identical except `gpt-4o` input x20 (HOME pointed at a temp dir with one fake Claude Code session, `LITELLM_URL` pointed at the local server by a driver script):
1. Silent runtime refresh, text and `--json`: file sha unchanged; one stderr line `prices not refreshed: gpt-4o.input: 2.5e-06 -> 5e-05 (20x); keeping the last usable catalog (fetched ..., 12.0 days old)...`; JSON `prices.refresh_rejected = {reason, catalogFetchedAt, catalogAgeDays: 12.0}`.
2. `--accept-price-changes` alone: exit 2, file unchanged.
3. `--refresh-prices`: exit 1 with rejection and hint, file unchanged.
4. Runtime refresh again: still rejected, file unchanged.
5. `--refresh-prices --accept-price-changes`: exit 0, stderr names the accepted change, file updated (`gpt-4o` input 5e-05).

## Limitations
- A rejected runtime refresh leaves `prices.json` old, so every later run re-fetches (up to the 30 s timeout) and re-prints the line until a human refreshes or the upstream change falls below the threshold. Same cost profile as an existing network failure; no rejection cache was added (no redesign).
- The override waives only >10x moves between positive rates. A model whose rate legitimately goes to zero or null is still rejected, by design.
- Output text of the staleness line is stable but unversioned; consumers should use the JSON fields.
- Guard scope is unchanged from #17 (input/output rates only; canary ids need normal maintenance).
- The scheduled workflow is unchanged and runs `cost.py --refresh-prices` as before; a real >10x upstream change still needs a human to run the override.

## Independent review
Independent review: pending
