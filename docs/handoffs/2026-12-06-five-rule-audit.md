# Handoff: five-rule audit remediation (skill-cost, issue #16)

Umbrella: gaia-research/gaia-skill-tree#2668. Audit issue: gaia-research/skill-cost#16 (Refs only).

## Findings addressed
- **F2** (rule 1, local-gap): the refresh smoke test only checked catalog size, so a 1000x rate move or a null rate for a flagship model could be committed by the bot.

## Implementation
- `cost.py`: new `check_refresh_delta(new, old)` placed beside `refresh_prices`, with `CANARY_FAMILIES` (one Claude, one GPT, one Gemini family; each family passes if any listed model has positive input and output rates) and `MAX_RATE_SHIFT = 10`. It rejects a model present in both catalogs whose input or output rate moved more than 10x either way, or went from positive to missing/zero. `refresh_prices` gets an opt-in `guard=False` parameter; when true it runs the check against the existing `prices.json` before the write, so a rejected refresh leaves the file untouched. The CLI `--refresh-prices` uses `guard=True` and exits 1 with an `error:` line on rejection. Runtime auto-refresh and `--run-report --refresh-prices` are unchanged (no guard), by design, to keep user-side behaviour identical.
- `.github/workflows/refresh-prices.yml`: no separate guard step (removed in the founder verdict round as redundant); the existing `python3 cost.py --refresh-prices` step now runs the guard and fails the job before "Commit if changed". Push/commit logic is unchanged.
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
- The workflow was not run on GitHub Actions (cannot be run here); its refresh step is the guarded CLI.

## Not addressed
- **F1** (bot commits straight to the default branch): out of scope per campaign decision; needs the owner's ruleset decision.

## Limitations
- Canary names are model ids that may be retired from the catalog; the families list several alternatives, but a future vendor rename would block refreshes until `CANARY_FAMILIES` is updated (fail-closed, visible in the workflow).
- The guard compares only input/output rates, not cache rates, and does not catch a coordinated change below 10x.
- The runtime auto-refresh path is deliberately unguarded.
- If `prices.json` is unreadable, the guard falls back to an empty old catalog, so only the canary check applies and the >10x check is skipped. Acceptable because CI always has the checked-out file.
- A legitimate upstream correction larger than 10x is rejected (fail-closed). Reviewer replay of the last 38 committed bot refreshes: 1 would have been rejected (7872f89d, 2026-11-07, jais models fixed ~1000x by LiteLLM). Until the follow-up override PR lands, a human must land such a correction via a reviewed PR. The bot never bypasses the guard.

## Owner decisions
- Whether to also guard runtime auto-refresh.
- F1: ruleset/PR gate for bot price commits.

## Founder verdict round (2026-12-06)
- Verdict: approved; proceed with the pricing refresh guard. Routine daily updates stay autonomous, no PRs for routine bot commits, canary ids maintained through normal maintenance. Pricing system not redesigned.
- Nit (a): verified the earlier `--refresh-prices` step runs the same guard against the checked-out (== HEAD) prices.json, so the extra workflow step was redundant; removed it. Commit/push logic untouched.
- Nit (b): documented the >10x correction limit (above, README, SKILL.md). The guarded operator override is planned as a separate follow-up PR and is NOT implemented here.
- Nit (c): `test (3.8)` fails because ubuntu-latest (26.04) has no Python 3.8; runner-image issue, CI intentionally not changed here.

## Reviewer nits (round 3)
- Fact: the scheduled price refresh on main has been failing since about 2026-11-19/23 because the main ruleset rejects the bot's direct push (GH013), so routine daily price commits are not landing today. Evidence: failing scheduled workflow runs on main with the GH013 push rejection in the log.
- Per the founder ruling, routine updates stay autonomous without PRs. That requires an owner settings decision (e.g. a ruleset bypass for the refresh bot). It is not done by this PR.
- `test (3.8)` red means the runner image lacks Python 3.8 (see nit (c) above), not a code failure.

Independent review: reviewed at cd5f07a (non-blocking nits only); re-review of the nit-fix HEAD pending.
