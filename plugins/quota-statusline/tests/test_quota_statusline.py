"""Unit and protocol tests for the quota status line plugin."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import quota_statusline as q  # noqa: E402

FIXTURES = ROOT / "fixtures"
NOW = 1797650000
SCRIPT = ROOT / "quota_statusline.py"


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class RemainingTests(unittest.TestCase):
    def test_remaining_is_complement_of_used(self):
        self.assertEqual(q.remaining_percent({"used_percent": 28.0}), 72.0)

    def test_remaining_is_clamped(self):
        self.assertEqual(q.remaining_percent({"used_percent": 104.0}), 0.0)
        self.assertEqual(q.remaining_percent({"used_percent": -3}), 100.0)

    def test_invalid_used_percent_is_unknown(self):
        self.assertIsNone(q.remaining_percent({"used_percent": None}))
        self.assertIsNone(q.remaining_percent({"used_percent": "12"}))
        self.assertIsNone(q.remaining_percent({"used_percent": True}))
        self.assertIsNone(q.remaining_percent(None))


class BarTests(unittest.TestCase):
    def test_bar_length_and_fill(self):
        self.assertEqual(q.progress_bar(100), "[██████████]")
        self.assertEqual(q.progress_bar(0), "[░░░░░░░░░░]")
        self.assertEqual(q.progress_bar(72), "[███████░░░]")
        self.assertEqual(q.progress_bar(41), "[████░░░░░░]")

    def test_bar_rounds_half_up_and_clamps(self):
        self.assertEqual(q.progress_bar(5), "[█░░░░░░░░░]")
        self.assertEqual(q.progress_bar(4), "[░░░░░░░░░░]")
        self.assertEqual(q.progress_bar(150), "[██████████]")
        self.assertEqual(q.progress_bar(-1), "[░░░░░░░░░░]")
        self.assertEqual(q.progress_bar(None), "[??????????]")

    def test_percent_format(self):
        self.assertEqual(q.format_percent(72.4), "72%")
        self.assertEqual(q.format_percent(0.4), "<1%")
        self.assertEqual(q.format_percent(0), "0%")
        self.assertEqual(q.format_percent(None), "--%")

    def test_colors(self):
        self.assertEqual(q.bar_color(72), "green")
        self.assertEqual(q.bar_color(17), "yellow")
        self.assertEqual(q.bar_color(4), "red")
        self.assertEqual(q.bar_color(None), "status-metadata")


class ResetTests(unittest.TestCase):
    def test_reset_formatting(self):
        self.assertEqual(q.format_reset(NOW + 2 * 3600 + 10 * 60, NOW), "resets 2h 10m")
        self.assertEqual(q.format_reset(NOW + 45 * 60, NOW), "resets 45m")
        self.assertEqual(q.format_reset(NOW + 3 * 86400 + 4 * 3600, NOW), "resets 3d 4h")
        self.assertEqual(q.format_reset(NOW + 2 * 86400, NOW), "resets 2d")
        self.assertEqual(q.format_reset(NOW + 20, NOW), "resets <1m")
        self.assertEqual(q.format_reset(NOW - 60, NOW), "resets soon")
        self.assertIsNone(q.format_reset(None, NOW))


class SelectionTests(unittest.TestCase):
    def test_normal_primary_5h_secondary_weekly(self):
        five, week = q.select_windows(fixture("normal"))
        self.assertEqual(five["window_minutes"], 300)
        self.assertEqual(week["window_minutes"], 10080)

    def test_swapped_windows_are_matched_by_duration(self):
        five, week = q.select_windows(fixture("swapped"))
        self.assertEqual(five["used_percent"], 10.0)
        self.assertEqual(week["used_percent"], 70.0)

    def test_weekly_only_primary(self):
        five, week = q.select_windows(fixture("weekly_only"))
        self.assertIsNone(five)
        self.assertEqual(week["used_percent"], 40.0)

    def test_missing_durations_fall_back_to_position(self):
        five, week = q.select_windows(fixture("no_durations"))
        self.assertEqual(five["used_percent"], 50.0)
        self.assertEqual(week["used_percent"], 25.0)

    def test_non_codex_limits_are_ignored(self):
        state = fixture("normal")
        state["account"]["rate_limits"][0]["limit_id"] = "other"
        self.assertEqual(q.select_windows(state), (None, None))

    def test_malformed_states_do_not_crash(self):
        for state in ({}, {"account": None}, {"account": {"rate_limits": "x"}}, [], None,
                      {"account": {"rate_limits": [{"limit_id": "codex", "primary_limit": 3}]}}):
            self.assertEqual(q.select_windows(state), (None, None))


class RenderTests(unittest.TestCase):
    def test_text_preview_normal(self):
        self.assertEqual(
            q.render_text(fixture("normal"), NOW),
            "5h    [███████░░░]  72% left  resets 2h 10m\n"
            "Week  [████░░░░░░]  41% left  resets 3d 4h",
        )

    def test_text_preview_missing(self):
        self.assertEqual(
            q.render_text(fixture("missing"), NOW),
            "5h    [??????????]       n/a\nWeek  [??????????]       n/a",
        )

    def test_ui_tree_shape(self):
        tree = q.render(fixture("low_quota"), NOW)
        self.assertEqual(tree["type"], "col")
        self.assertEqual(len(tree["children"]), 2)
        first, second = tree["children"]
        self.assertEqual(first["children"][0]["children"], ["5h"])
        self.assertEqual(first["children"][1]["children"], ["[░░░░░░░░░░]"])
        self.assertEqual(first["children"][1]["props"]["color"], "red")
        self.assertEqual(first["children"][2], "4% left")
        self.assertEqual(second["children"][0]["children"], ["Week"])
        self.assertEqual(second["children"][1]["props"]["color"], "yellow")
        self.assertEqual(second["children"][2], "17% left")

    def test_ui_tree_uses_only_v1_elements(self):
        allowed = {"text", "row", "col", "bold", "italic"}

        def walk(node):
            if isinstance(node, str) or node is None:
                return
            self.assertIn(node["type"], allowed)
            for child in node.get("children", []):
                walk(child)

        for name in ("normal", "missing", "weekly_only"):
            walk(q.render(fixture(name), NOW))


class ProtocolTests(unittest.TestCase):
    def run_server(self, requests, cwd=None):
        payload = "".join(
            (r if isinstance(r, str) else json.dumps(r)) + "\n" for r in requests
        )
        proc = subprocess.run(
            [sys.executable, "-u", str(SCRIPT)],
            input=payload,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_full_mcp_handshake_and_read(self):
        replies = self.run_server(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "resources/read",
                    "params": {
                        "uri": q.URI,
                        "_meta": {"com.openai/codex-statusline-state": fixture("normal")},
                    },
                },
                {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "ui://other"}},
                {"jsonrpc": "2.0", "id": 6, "method": "no/such"},
                "not json",
                {"jsonrpc": "2.0", "id": 7, "method": "ping"},
            ]
        )
        self.assertEqual(len(replies), 8)  # the notification gets no reply
        by_id = {r["id"]: r for r in replies}
        self.assertEqual(by_id[1]["result"]["capabilities"], {"tools": {}, "resources": {}})
        tool = by_id[2]["result"]["tools"][0]
        self.assertEqual(tool["name"], "quota")
        self.assertEqual(
            tool["_meta"]["openai/ui"]["entrypoints"],
            [{"type": "statusline", "resourceUri": q.URI}],
        )
        self.assertEqual(by_id[3]["result"]["resources"][0]["uri"], q.URI)
        content = by_id[4]["result"]["contents"][0]
        self.assertEqual(content["mimeType"], "application/json")
        tree = json.loads(content["text"])
        self.assertEqual(tree["children"][0]["children"][1]["children"], ["[███████░░░]"])
        self.assertEqual(tree["children"][1]["children"][1]["children"], ["[████░░░░░░]"])
        self.assertEqual(by_id[5]["error"]["code"], -32602)
        self.assertEqual(by_id[6]["error"]["code"], -32601)
        self.assertEqual(by_id[None]["error"]["code"], -32700)
        self.assertEqual(by_id[7]["result"], {})

    def test_read_without_state_shows_unavailable(self):
        replies = self.run_server(
            [{"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": q.URI}}]
        )
        tree = json.loads(replies[0]["result"]["contents"][0]["text"])
        self.assertEqual(tree["children"][0]["children"][2], "n/a")

    def test_plugin_mcp_config_launches_from_plugin_root(self):
        config = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
        server = config["mcpServers"]["quota_statusline"]
        self.assertEqual(server["cwd"], ".")
        proc = subprocess.run(
            [server["command"], *server["args"]],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
            capture_output=True,
            text=True,
            cwd=ROOT / server["cwd"],
            timeout=20,
        )
        self.assertEqual(json.loads(proc.stdout)["result"]["tools"][0]["name"], "quota")

    def test_manifest_names_match_marketplace(self):
        manifest = json.loads((ROOT / ".codex-plugin" / "plugin.json").read_text())
        marketplace = json.loads(
            (ROOT.parent / ".agents" / "plugins" / "marketplace.json").read_text()
        )
        self.assertEqual(manifest["name"], "quota-statusline")
        entry = marketplace["plugins"][0]
        self.assertEqual(entry["name"], manifest["name"])
        self.assertTrue((ROOT.parent / entry["source"]["path"] / ".codex-plugin" / "plugin.json").is_file())

    def test_render_cli(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--render", str(FIXTURES / "normal.json"), "--now", str(NOW)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("5h    [███████░░░]  72% left", proc.stdout)


if __name__ == "__main__":
    unittest.main()
