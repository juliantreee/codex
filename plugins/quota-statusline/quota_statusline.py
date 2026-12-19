#!/usr/bin/env python3
"""Codex status line plugin: remaining 5-hour and weekly quota as progress bars.

Runs as a stdio MCP server (newline-delimited JSON-RPC). Codex reads the
resource ``ui://quota-statusline/footer`` and passes the displayed thread's
snapshot in ``params._meta["com.openai/codex-statusline-state"]``. The snapshot's
``account.rate_limits`` carries the ``codex`` limit with ``primary_limit`` and
``secondary_limit`` windows (``used_percent``, ``window_minutes``, ``resets_at``).

Command line:
  quota_statusline.py                 run the MCP server (used by Codex)
  quota_statusline.py --render FILE   print the bars for a snapshot JSON file
                                      (``-`` reads stdin); add --json to print
                                      the UI tree instead
"""

import json
import math
import sys
import time

URI = "ui://quota-statusline/footer"
SERVER_NAME = "quota-statusline"
TOOL = {
    "name": "quota",
    "title": "Quota bars (5h / weekly)",
    "description": "Show remaining 5-hour and weekly Codex quota as progress bars.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}

BAR_SEGMENTS = 10
BAR_FILLED = "\u2588"  # █
BAR_EMPTY = "\u2591"  # ░
FIVE_HOURS_MINUTES = 5 * 60
WEEK_MINUTES = 7 * 24 * 60
LOW_REMAINING_PERCENT = 20
CRITICAL_REMAINING_PERCENT = 5


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _approx(minutes, expected):
    return expected * 0.95 <= minutes <= expected * 1.05


def window_kind(window):
    """Classify a window by its length, like Codex's own status line labels."""
    minutes = _number(window.get("window_minutes")) if isinstance(window, dict) else None
    if minutes is None:
        return None
    minutes = max(0.0, minutes)
    if _approx(minutes, FIVE_HOURS_MINUTES):
        return "five_hour"
    if _approx(minutes, WEEK_MINUTES):
        return "weekly"
    return "other"


def codex_snapshot(state):
    account = state.get("account") if isinstance(state, dict) else None
    limits = account.get("rate_limits") if isinstance(account, dict) else None
    if not isinstance(limits, list):
        return None
    for snapshot in limits:
        if isinstance(snapshot, dict) and snapshot.get("limit_id") == "codex":
            return snapshot
    return None


def select_windows(state):
    """Return (five_hour_window, weekly_window); either may be None.

    Mirrors the built-in ``five-hour-limit`` / ``weekly-limit`` selection:
    match by window length first; otherwise the primary window is the 5-hour
    window unless it is weekly, and the secondary window is the weekly one.
    """
    snapshot = codex_snapshot(state)
    if snapshot is None:
        return None, None
    primary = snapshot.get("primary_limit")
    secondary = snapshot.get("secondary_limit")
    primary = primary if isinstance(primary, dict) else None
    secondary = secondary if isinstance(secondary, dict) else None

    five_hour = None
    if primary is not None and window_kind(primary) == "five_hour":
        five_hour = primary
    elif (
        secondary is not None
        and window_kind(secondary) == "five_hour"
        and (window_kind(primary) == "weekly" or window_kind(secondary) == "weekly")
    ):
        five_hour = secondary
    elif primary is not None and window_kind(primary) != "weekly":
        five_hour = primary
    elif (
        primary is not None
        and window_kind(primary) == "weekly"
        and secondary is not None
        and window_kind(secondary) != "weekly"
    ):
        five_hour = secondary

    weekly = None
    if primary is not None and window_kind(primary) == "weekly":
        weekly = primary
    elif secondary is not None and window_kind(secondary) == "weekly":
        weekly = secondary
    elif secondary is not None and secondary is not five_hour:
        weekly = secondary
    return five_hour, weekly


def remaining_percent(window):
    """Remaining allowance in percent (0..100), or None when unknown."""
    if not isinstance(window, dict):
        return None
    used = _number(window.get("used_percent"))
    if used is None:
        return None
    return min(100.0, max(0.0, 100.0 - used))


def progress_bar(remaining, segments=BAR_SEGMENTS):
    """Bar whose filled part is the remaining quota, like Codex's /status card."""
    if remaining is None:
        return "[" + "?" * segments + "]"
    filled = int(math.floor(remaining / 100.0 * segments + 0.5))
    filled = max(0, min(segments, filled))
    return "[" + BAR_FILLED * filled + BAR_EMPTY * (segments - filled) + "]"


def format_percent(remaining):
    if remaining is None:
        return "--%"
    if 0 < remaining < 1:
        return "<1%"
    return f"{int(math.floor(remaining + 0.5))}%"


def format_reset(resets_at, now):
    resets_at = _number(resets_at)
    if resets_at is None:
        return None
    delta = resets_at - now
    if delta <= 0:
        return "resets soon"
    minutes = int(delta // 60)
    if minutes < 1:
        return "resets <1m"
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    if days:
        return f"resets {days}d {hours}h" if hours else f"resets {days}d"
    if hours:
        return f"resets {hours}h {mins:02d}m"
    return f"resets {mins}m"


def bar_color(remaining):
    if remaining is None:
        return "status-metadata"
    if remaining <= CRITICAL_REMAINING_PERCENT:
        return "red"
    if remaining <= LOW_REMAINING_PERCENT:
        return "yellow"
    return "green"


def quota_rows(state, now=None):
    """Plain description of the two rows: label, bar, remaining, reset text."""
    now = time.time() if now is None else now
    five_hour, weekly = select_windows(state if isinstance(state, dict) else {})
    rows = []
    for label, window in (("5h", five_hour), ("Week", weekly)):
        remaining = remaining_percent(window)
        rows.append(
            {
                "label": label,
                "bar": progress_bar(remaining),
                "remaining": remaining,
                "percent": format_percent(remaining),
                "reset": format_reset(window.get("resets_at"), now) if window else None,
                "available": window is not None and remaining is not None,
            }
        )
    return rows


def render(state, now=None):
    """Return the UI tree for one status line read."""
    children = []
    for row in quota_rows(state, now):
        parts = [
            {"type": "text", "props": {"color": "status-limit"}, "children": [row["label"]]},
            {
                "type": "text",
                "props": {"color": bar_color(row["remaining"]), "preserveWhitespace": True},
                "children": [row["bar"]],
            },
            f"{row['percent']} left" if row["available"] else "n/a",
        ]
        if row["reset"]:
            parts.append(
                {"type": "text", "props": {"color": "status-metadata"}, "children": [row["reset"]]}
            )
        children.append({"type": "row", "props": {"gap": 1}, "children": parts})
    return {"type": "col", "props": {"gap": 0}, "children": children}


def render_text(state, now=None):
    """Plain-text preview of the footer, one line per quota window."""
    rows = quota_rows(state, now)
    lines = []
    width = max(len(row["label"]) for row in rows)
    for row in rows:
        value = f"{row['percent']} left" if row["available"] else "n/a"
        line = f"{row['label']:<{width}}  {row['bar']}  {value:>8}"
        if row["reset"]:
            line += f"  {row['reset']}"
        lines.append(line)
    return "\n".join(lines)


def respond(method, params):
    if method == "initialize":
        version = params.get("protocolVersion", "2025-06-18")
        return {
            "protocolVersion": version if isinstance(version, str) else "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": SERVER_NAME, "version": "0.1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        if params.get("name") != TOOL["name"]:
            raise ValueError("Unknown tool name")
        return {"content": [{"type": "text", "text": f"The status line resource is {URI}."}]}
    if method == "resources/list":
        return {"resources": [{"name": "footer", "uri": URI, "mimeType": "application/json"}]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise ValueError("Unknown resource URI")
        meta = params.get("_meta") or {}
        state = meta.get("com.openai/codex-statusline-state", {}) if isinstance(meta, dict) else {}
        return {
            "contents": [
                {
                    "uri": URI,
                    "mimeType": "application/json",
                    "text": json.dumps(render(state), ensure_ascii=False),
                }
            ]
        }
    raise KeyError(method)


def serve(stdin, stdout):
    for line in stdin:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(request.get("method"), str):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in request:
                continue  # notification
            else:
                reply["id"] = request["id"]
                params = request.get("params") or {}
                if not isinstance(params, dict):
                    raise ValueError("params must be an object")
                reply["result"] = respond(request["method"], params)
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except (TypeError, ValueError, AttributeError):
            reply["error"] = {"code": -32602, "message": "Invalid parameters"}
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()


def main(argv):
    if len(argv) >= 2 and argv[1] == "--render":
        if len(argv) < 3:
            print(
                "usage: quota_statusline.py --render FILE|- [--json] [--now UNIX]",
                file=sys.stderr,
            )
            return 2
        raw = sys.stdin.read() if argv[2] == "-" else open(argv[2], encoding="utf-8").read()
        state = json.loads(raw)
        now = float(argv[argv.index("--now") + 1]) if "--now" in argv else None
        if "--json" in argv:
            print(json.dumps(render(state, now), ensure_ascii=False, indent=2))
        else:
            print(render_text(state, now))
        return 0
    serve(sys.stdin.buffer, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
