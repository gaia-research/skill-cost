"""Offline regression tests for validation and transactional price refresh."""

import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest import mock

import cost


class PriceRefreshTests(unittest.TestCase):
    CATALOG = {
        "test-model": {
            "input_cost_per_token": 0.000001,
            "output_cost_per_token": 0.000002,
            "cache_read_input_token_cost": 0,
            "litellm_provider": "test",
        }
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "prices.json"
        self.old = b'{"old-model": {"input": 1, "output": 2}}\n'
        self.path.write_bytes(self.old)
        patcher = mock.patch.object(cost, "PRICES_JSON", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        # These tests are about the catalog cache only; keep the bundled overrides out.
        ov = mock.patch.object(cost, "PRICE_OVERRIDES_JSON", Path(self.tmp.name) / "no_overrides.json")
        ov.start()
        self.addCleanup(ov.stop)

    def response(self, payload):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = payload.encode("utf-8")
        return mock.patch.object(cost.urllib.request, "urlopen", return_value=response)

    def assert_cache_preserved(self):
        self.assertEqual(self.path.read_bytes(), self.old)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_success_replaces_cache_with_pruned_catalog_and_provenance(self):
        self.path.chmod(0o640)
        replace = os.replace

        def checked_replace(source, destination):
            self.assertEqual(Path(source).parent, self.path.parent)
            self.assertEqual(self.path.read_bytes(), self.old)
            self.assertEqual(json.loads(Path(source).read_text())["test-model"]["input"], 1e-6)
            replace(source, destination)

        with self.response(json.dumps(self.CATALOG)), \
             mock.patch.object(cost.os, "replace", side_effect=checked_replace) as swapped:
            prices = cost.refresh_prices(quiet=True)
        swapped.assert_called_once()
        self.assertEqual(json.loads(self.path.read_text()), prices)
        self.assertEqual(prices["test-model"]["cache_read"], 0)
        self.assertEqual(prices["_meta"]["model_count"], 1)
        self.assertEqual(prices["_meta"]["source_url"], cost.LITELLM_URL)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_empty_malformed_and_non_object_catalogs_preserve_cache(self):
        for payload in ["{}", "[]", "null", "{broken", '{"model": {}}']:
            with self.subTest(payload=payload), self.response(payload):
                with self.assertRaises(ValueError):
                    cost.refresh_prices(quiet=True)
                self.assert_cache_preserved()

    def test_invalid_rates_preserve_cache(self):
        for field in ("input_cost_per_token", "output_cost_per_token",
                      "cache_read_input_token_cost", "cache_creation_input_token_cost",
                      "cache_creation_input_token_cost_above_1hr"):
            for value in (-1, True, "1.0", float("nan"), float("inf")):
                entry = {**self.CATALOG["test-model"], field: value}
                with self.subTest(field=field, value=value), \
                     self.response(json.dumps({"test-model": entry})):
                    with self.assertRaises(ValueError):
                        cost.refresh_prices(quiet=True)
                    self.assert_cache_preserved()

    def test_write_or_replace_failure_preserves_cache_and_removes_staging_file(self):
        for target in ("json.dump", "os.fsync", "os.replace"):
            def fail(*args, **kwargs):
                if target == "json.dump":
                    args[1].write('{"partial":')
                raise OSError("simulated failure")

            with self.subTest(target=target), self.response(json.dumps(self.CATALOG)), \
                 mock.patch("cost." + target, side_effect=fail):
                with self.assertRaises(OSError):
                    cost.refresh_prices(quiet=True)
                self.assert_cache_preserved()

    def test_failed_auto_refresh_falls_back_to_unchanged_cache(self):
        with self.response("{}"), \
             mock.patch.object(cost, "_prices_age_days", return_value=100), \
             mock.patch.dict(os.environ, {"SKILL_COST_NO_AUTO_REFRESH": "0"}), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            prices = cost.load_prices()
        self.assertEqual(prices, json.loads(self.old))
        self.assertIn("using cached copy", err.getvalue())
        self.assert_cache_preserved()

    def test_write_false_does_not_create_or_modify_files(self):
        with self.response(json.dumps(self.CATALOG)):
            prices = cost.refresh_prices(write=False, quiet=True)
        self.assertIn("test-model", prices)
        self.assert_cache_preserved()

    def test_success_can_create_a_missing_cache(self):
        self.path.unlink()
        with self.response(json.dumps(self.CATALOG)):
            prices = cost.refresh_prices(quiet=True)
        self.assertEqual(json.loads(self.path.read_text()), prices)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_network_failure_preserves_cache(self):
        with mock.patch.object(cost.urllib.request, "urlopen", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                cost.refresh_prices(quiet=True)
        self.assert_cache_preserved()

    # --- refresh guard (check_refresh_delta / refresh_prices(guard=True)) ---

    @staticmethod
    def entry(inp, out):
        return {"input_cost_per_token": inp, "output_cost_per_token": out}

    def guard_catalog(self, **overrides):
        base = {
            "claude-sonnet-4-5": self.entry(3e-06, 1.5e-05),
            "gpt-4o": self.entry(2.5e-06, 1e-05),
            "gemini-2.5-pro": self.entry(1.25e-06, 1e-05),
        }
        base.update(overrides)
        return base

    def seed_cache(self, catalog):
        with self.response(json.dumps(catalog)):
            cost.refresh_prices(quiet=True)
        self.old = self.path.read_bytes()

    def test_guard_normal_refresh_passes_and_replaces_cache(self):
        self.seed_cache(self.guard_catalog())
        new = self.guard_catalog(**{"claude-sonnet-4-5": self.entry(3.3e-06, 1.5e-05),
                                    "brand-new-model": self.entry(1e-06, 2e-06)})
        with self.response(json.dumps(new)):
            prices = cost.refresh_prices(quiet=True, guard=True)
        self.assertEqual(prices["claude-sonnet-4-5"]["input"], 3.3e-06)
        self.assertEqual(json.loads(self.path.read_text()), prices)

    def test_guard_rejects_rate_moving_more_than_10x_and_preserves_cache(self):
        self.seed_cache(self.guard_catalog())
        for field_name, bad in (("input", 3e-03), ("output", 1.5e-08)):
            inp, out = (bad, 1.5e-05) if field_name == "input" else (3e-06, bad)
            new = self.guard_catalog(**{"claude-sonnet-4-5": self.entry(inp, out)})
            with self.subTest(field=field_name), self.response(json.dumps(new)):
                with self.assertRaisesRegex(ValueError, "claude-sonnet-4-5"):
                    cost.refresh_prices(quiet=True, guard=True)
                self.assert_cache_preserved()

    def test_guard_rejects_missing_canary_rates_and_preserves_cache(self):
        self.seed_cache(self.guard_catalog())
        for broken in (self.entry(None, 1e-05), self.entry(1e-06, None), self.entry(0, 0)):
            new = self.guard_catalog(**{"gpt-4o": broken})
            with self.subTest(broken=broken), self.response(json.dumps(new)):
                with self.assertRaises(ValueError):
                    cost.refresh_prices(quiet=True, guard=True)
                self.assert_cache_preserved()
        no_gemini = self.guard_catalog()
        del no_gemini["gemini-2.5-pro"]
        with self.response(json.dumps(no_gemini)):
            with self.assertRaisesRegex(ValueError, "gemini"):
                cost.refresh_prices(quiet=True, guard=True)
            self.assert_cache_preserved()

    def test_unguarded_refresh_keeps_existing_behavior(self):
        self.seed_cache(self.guard_catalog())
        with self.response(json.dumps({"test-model": self.entry(1e-06, 2e-06)})):
            prices = cost.refresh_prices(quiet=True)
        self.assertIn("test-model", prices)

    def test_cli_refresh_prices_exits_nonzero_on_rejection(self):
        self.seed_cache(self.guard_catalog())
        new = self.guard_catalog(**{"gpt-4o": self.entry(2.5e-03, 1e-05)})
        with self.response(json.dumps(new)), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(cost.main(["--refresh-prices"]), 1)
        self.assertIn("price refresh rejected", err.getvalue())
        self.assert_cache_preserved()

    # --- guarded runtime auto-refresh and the operator-only override ---

    def seed_old_catalog(self, age_days=10):
        """Write a usable prices.json fetched `age_days` ago and make it stale by mtime."""
        catalog = {
            "claude-sonnet-4-5": {"input": 3e-06, "output": 1.5e-05},
            "gpt-4o": {"input": 2.5e-06, "output": 1e-05},
            "gemini-2.5-pro": {"input": 1.25e-06, "output": 1e-05},
            "_meta": {"fetched_at": (datetime.now(timezone.utc) - timedelta(days=age_days))
                      .strftime("%Y-%m-%dT%H:%M:%SZ")},
        }
        self.path.write_text(json.dumps(catalog), encoding="utf-8")
        self.old = self.path.read_bytes()
        stamp = time.time() - age_days * 86400
        os.utime(self.path, (stamp, stamp))
        return catalog

    def shifted(self):
        """A fetched catalog whose gpt-4o input moved 20x: guard-rejected, operator-acceptable."""
        return self.guard_catalog(**{"gpt-4o": self.entry(5e-05, 1e-05)})

    def runtime_load(self, payload, **kw):
        err = StringIO()
        with self.response(json.dumps(payload)), \
             mock.patch.dict(os.environ, {"SKILL_COST_NO_AUTO_REFRESH": "0"}), \
             mock.patch("sys.stderr", err):
            prices = cost.load_prices(**kw)
        return prices, err.getvalue()

    def test_runtime_refresh_rejected_keeps_old_catalog_and_reports_staleness(self):
        self.seed_old_catalog(age_days=10)
        prices, err = self.runtime_load(self.shifted())
        self.assert_cache_preserved()
        self.assertEqual(prices["gpt-4o"]["input"], 2.5e-06)
        self.assertEqual(err.count("\n"), 1, err)
        self.assertIn("prices not refreshed", err)
        self.assertIn("gpt-4o.input", err)
        self.assertIn("10.0 days old", err)
        info = prices["_refreshRejected"]
        self.assertIn("gpt-4o.input", info["reason"])
        self.assertEqual(info["catalogAgeDays"], 10.0)
        self.assertTrue(info["catalogFetchedAt"].endswith("Z"))

    def test_runtime_refresh_still_accepts_a_normal_catalog(self):
        self.seed_old_catalog()
        new = self.guard_catalog(**{"gpt-4o": self.entry(2.6e-06, 1e-05)})
        prices, err = self.runtime_load(new)
        self.assertEqual(prices["gpt-4o"]["input"], 2.6e-06)
        self.assertEqual(json.loads(self.path.read_text())["gpt-4o"]["input"], 2.6e-06)
        self.assertNotIn("_refreshRejected", prices)
        self.assertEqual(err, "")

    def test_runtime_refresh_never_passes_the_override(self):
        self.seed_old_catalog()
        with mock.patch.object(cost, "refresh_prices", side_effect=OSError("stop")) as fetch, \
             mock.patch.dict(os.environ, {"SKILL_COST_NO_AUTO_REFRESH": "0"}), \
             mock.patch("sys.stderr", new_callable=StringIO):
            cost.load_prices()
        kwargs = fetch.call_args.kwargs
        self.assertIs(kwargs["guard"], True)
        self.assertFalse(kwargs.get("accept_changes", False))

    def test_runtime_refresh_rejects_even_when_the_operator_flag_was_never_given(self):
        # There is no environment-variable route to the override: only the CLI flag, and
        # only together with --refresh-prices.
        self.seed_old_catalog()
        with mock.patch.dict(os.environ, {"SKILL_COST_ACCEPT_PRICE_CHANGES": "1"}):
            prices, _ = self.runtime_load(self.shifted())
        self.assertEqual(prices["gpt-4o"]["input"], 2.5e-06)
        self.assert_cache_preserved()

    def test_accept_flag_without_refresh_prices_is_a_usage_error(self):
        with mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(cost.main(["--accept-price-changes"]), 2)
        self.assertIn("only valid with --refresh-prices", err.getvalue())

    def test_explicit_refresh_rejects_a_shift_with_an_override_hint(self):
        self.seed_old_catalog()
        with self.response(json.dumps(self.shifted())), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(cost.main(["--refresh-prices"]), 1)
        self.assertIn("--accept-price-changes", err.getvalue())
        self.assert_cache_preserved()

    def test_explicit_override_accepts_the_shift_and_says_so(self):
        self.seed_old_catalog()
        with self.response(json.dumps(self.shifted())), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(cost.main(["--refresh-prices", "--accept-price-changes"]), 0)
        self.assertEqual(json.loads(self.path.read_text())["gpt-4o"]["input"], 5e-05)
        self.assertIn("accepted 1 rate change(s)", err.getvalue())
        self.assertIn("gpt-4o.input", err.getvalue())

    def test_override_waives_only_the_rate_shift_check(self):
        self.seed_old_catalog()
        for broken in (self.entry(None, 1e-05), self.entry(0, 0)):
            new = self.guard_catalog(**{"gpt-4o": broken})
            with self.subTest(broken=broken), self.response(json.dumps(new)), \
                 mock.patch("sys.stderr", new_callable=StringIO):
                self.assertEqual(cost.main(["--refresh-prices", "--accept-price-changes"]), 1)
                self.assert_cache_preserved()
        no_gemini = self.guard_catalog()
        del no_gemini["gemini-2.5-pro"]
        with self.response(json.dumps(no_gemini)), mock.patch("sys.stderr", new_callable=StringIO):
            self.assertEqual(cost.main(["--refresh-prices", "--accept-price-changes"]), 1)
        self.assert_cache_preserved()

    def test_run_report_refresh_is_guarded_and_honours_the_override(self):
        self.seed_old_catalog()
        with self.response(json.dumps(self.shifted())), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(cost.main(["--run-report", "--refresh-prices"]), 1)
        self.assertIn("price refresh rejected", err.getvalue())
        self.assert_cache_preserved()
        with self.response(json.dumps(self.shifted())), \
             mock.patch("sys.stderr", new_callable=StringIO):
            self.assertEqual(
                cost.main(["--run-report", "--refresh-prices", "--accept-price-changes"]), 0)
        self.assertEqual(json.loads(self.path.read_text())["gpt-4o"]["input"], 5e-05)

    def test_unreadable_catalog_is_not_replaced_by_a_runtime_refresh(self):
        self.path.write_bytes(b"{not json")
        self.old = self.path.read_bytes()
        stamp = time.time() - 30 * 86400
        os.utime(self.path, (stamp, stamp))
        prices, err = self.runtime_load(self.guard_catalog())
        self.assert_cache_preserved()
        self.assertIn("unreadable", err)
        self.assertIn("in memory only", err)
        self.assertIn("claude-sonnet-4-5", prices)
        self.assertIn("unreadable", prices["_refreshRejected"]["reason"])

    def test_explicit_refresh_repairs_an_unreadable_catalog_and_says_canary_only(self):
        self.path.write_bytes(b"{not json")
        with self.response(json.dumps(self.guard_catalog())), \
             mock.patch("sys.stderr", new_callable=StringIO) as err:
            self.assertEqual(cost.main(["--refresh-prices"]), 0)
        self.assertIn("only the canary check", err.getvalue())
        self.assertIn("claude-sonnet-4-5", json.loads(self.path.read_text()))

    def test_runtime_fetch_with_no_catalog_is_canary_checked(self):
        self.path.unlink()
        with self.response(json.dumps({"test-model": self.entry(1e-06, 2e-06)})), \
             mock.patch.dict(os.environ, {"SKILL_COST_NO_AUTO_REFRESH": "0"}), \
             mock.patch("sys.stderr", new_callable=StringIO):
            with self.assertRaises(cost.PriceRefreshRejected):
                cost.load_prices()
        self.assertFalse(self.path.exists())

    def test_json_output_reports_a_rejected_runtime_refresh(self):
        self.seed_old_catalog(age_days=10)
        log = Path(self.tmp.name) / "session.jsonl"
        log.write_text(json.dumps({
            "type": "assistant", "uuid": "u1", "requestId": "r1", "sessionId": "s1",
            "cwd": "/work", "isSidechain": False, "timestamp": "2026-01-01T00:00:01.000Z",
            "message": {"id": "m1", "model": "claude-sonnet-4-5",
                        "usage": {"input_tokens": 10, "output_tokens": 100}}}) + "\n",
            encoding="utf-8")
        out = StringIO()
        with self.response(json.dumps(self.shifted())), \
             mock.patch.object(cost, "discover", return_value=[str(log)]), \
             mock.patch.dict(os.environ, {"SKILL_COST_NO_AUTO_REFRESH": "0"}), \
             mock.patch("sys.stderr", new_callable=StringIO), redirect_stdout(out):
            code = cost.main(["--json", "--harness", "claude-code"])
        self.assertEqual(code, 0)
        rejected = json.loads(out.getvalue())["prices"]["refresh_rejected"]
        self.assertIn("gpt-4o.input", rejected["reason"])
        self.assertEqual(rejected["catalogAgeDays"], 10.0)

    def test_scheduled_workflow_never_passes_the_operator_override(self):
        workflow = (Path(__file__).parent / ".github" / "workflows" / "refresh-prices.yml")
        text = workflow.read_text(encoding="utf-8")
        self.assertIn("cost.py --refresh-prices", text)  # the pin is reading the right step
        self.assertNotIn("accept-price-changes", text)
        self.assertNotIn("accept_price_changes", text.lower().replace("-", "_"))


if __name__ == "__main__":
    unittest.main()
