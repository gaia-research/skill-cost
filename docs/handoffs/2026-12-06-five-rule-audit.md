# Handoff: five-rule audit remediation (skill-cost, issue #16)

Umbrella: gaia-research/gaia-skill-tree#2668. Audit issue: gaia-research/skill-cost#16 (Refs only).

## Findings addressed
- **F2** (rule 1, local-gap): the refresh smoke test only checked catalog size, so a 1000x rate move or a null rate for a flagship model could be committed by the bot.

## Implementation
- `cost.py`: new `check_refresh_delta(new, old)` placed beside `refresh_prices`, with `CANARY_FAMILIES` (one Claude, one GPT, one Gemini family; each family passes if any listed model has positive input and output rates) and `MAX_RATE_SHIFT = 10`. It rejects a model present in both catalogs whose input or output rate moved more than 10x either way, or went from positive to missing/zero. `refresh_prices` gets an opt-in `guard=False` parameter; when true it runs the check against the existing `prices.json` before the write, so a rejected refresh leaves the file untouched. The CLI `--refresh-prices` uses `guard=True` and exits 1 with an `error:` line on rejection. Runtime auto-refresh and `--run-report --refresh-prices` are unchanged (no guard), by design, to keep user-side behaviour identical.
- `.github/workflows/refresh-prices.yml`: new step "Reject implausible price moves" after the existing smoke test and before "Commit if changed"; it compares `prices.json` with `git show HEAD:prices.json` via the same function. Push/commit logic is unchanged.
- `test_price_refresh.py`: five offline tests added to the existing `PriceRefreshTests` harness.
- Not touched: `prices.json`, the price lookup code (open PR #15), the workflow commit/push logic.

## Validation evidence
- `python3 -m unittest -q test_price_refresh` with fix: 13 tests, OK.
- Same command with `cost.py` stashed back to the pre-fix version: FAILED (failures=1, errors=7), i.e. the new tests fail without the fix.
- `python3 -m unittest -q` (full suite) with fix: 167 tests, OK (162 before).
- Workflow YAML parses (`yaml.safe_load`).

## Real-usage exercise
- Against the committed `prices.json`: `check_refresh_delta(d, d)` passes; multiplying `claude-sonnet-4-5.input` by 1000 is rejected with `claude-sonnet-4-5.input: 3e-06 -> 0.003 (1e+03x)`; nulling all GPT family output rates is rejected with the canary message.
- Live fetch from LiteLLM via `refresh_prices(guard=True)` against a scratch copy of `prices.json` (repo file not modified): passed the guard (5102 entries).
- The workflow step itself was not run on GitHub Actions (cannot be run here); its command is a thin call to the same function.

## Not addressed
- **F1** (bot commits straight to the default branch): out of scope per campaign decision; needs the owner's ruleset decision.

## Limitations
- Canary names are model ids that may be retired from the catalog; the families list several alternatives, but a future vendor rename would block refreshes until `CANARY_FAMILIES` is updated (fail-closed, visible in the workflow).
- The guard compares only input/output rates, not cache rates, and does not catch a coordinated change below 10x.
- The runtime auto-refresh path is deliberately unguarded.

## Owner decisions
- Whether to also guard runtime auto-refresh.
- F1: ruleset/PR gate for bot price commits.

Independent review: pending (separate reviewer, recorded by campaign lead).
