#!/usr/bin/env python3
"""Tests for scripts/cost.js — every command, run as a subprocess in a temporary sandbox.

HOME, the cost-log directory and the git config all point into a temp dir, so the user's
real ~/.claude and git settings are never read or written. No network.
Prints one `ok  <name>` or `FAIL <name>` line per check; exits 1 if any check fails.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COST_JS = ROOT / "scripts" / "cost.js"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
RATES = json.loads((ROOT / "config" / "modelcost.json").read_text())
FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"ok  {name}")
    else:
        FAILS.append(name)
        print(f"FAIL {name}" + (f" — {detail}" if detail else ""))


class Sandbox:
    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.home = self.tmp / "home"
        self.logs = self.tmp / "logs"
        self.home.mkdir()
        (self.home / ".claude" / "projects").mkdir(parents=True)
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[user]\n\tname = Test User\n\temail = t@example.invalid\n")
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "CLAUDE_COST_LOG_DIR": str(self.logs),
            "CLAUDE_PLUGIN_ROOT": str(ROOT),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(gitconfig),
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            "LANG": "C.UTF-8",
        }

    def repo(self, name, remote=None):
        d = self.tmp / name
        d.mkdir()
        if remote is not None:
            subprocess.run(["git", "init", "-q", str(d)], env=self.env, check=True)
            subprocess.run(["git", "-C", str(d), "remote", "add", "origin", remote], env=self.env, check=True)
        return d

    def run(self, *args, project=None, stdin=None, env=None):
        e = dict(self.env)
        if project is not None:
            e["CLAUDE_PROJECT_DIR"] = str(project)
        e.update(env or {})
        r = subprocess.run(["node", str(COST_JS), *args], cwd=str(project or self.tmp), env=e,
                           input=stdin, capture_output=True, text=True, timeout=30)
        return r.returncode, ANSI.sub("", r.stdout), r.stderr

    def state(self):
        p = self.logs / "state.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def log_entries(self, project_id):
        safe = re.sub(r"[^a-zA-Z0-9_\-]", "_", project_id)
        p = self.logs / f"{safe}.jsonl"
        if not p.exists():
            return None
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def assistant(msg_id, model, inp, out, cw=0, cr=0, session="S1", ts="2026-12-01T10:00:00Z"):
    return json.dumps({"type": "assistant", "sessionId": session, "timestamp": ts,
                       "message": {"id": msg_id, "model": model, "usage": {
                           "input_tokens": inp, "output_tokens": out,
                           "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}}})


def cost(tier, inp, out, cw=0, cr=0):
    r = RATES[tier]
    return (inp * r["input"] + out * r["output"] + cw * r["cacheWrite"] + cr * r["cacheRead"]) / 1e6


def stop_hook(sb, transcript, cwd, session="S1"):
    return sb.run("log", stdin=json.dumps({"transcript_path": str(transcript), "cwd": str(cwd), "session_id": session}))


def main():
    with tempfile.TemporaryDirectory(prefix="ck-cost-test-") as tmp:
        sb = Sandbox(tmp)
        proj = sb.repo("widget", "git@github.com:acme/widget.git")
        pid = "acme/widget"

        # ── project identity ──
        rc, out, _ = sb.run("report", project=proj)
        check("report with no data names the project from an SSH remote", rc == 0 and f"No usage data yet for {pid}" in out, out)
        https = sb.repo("https-proj", "https://github.com/acme/gadget.git")
        _, out, _ = sb.run("report", project=https)
        check("project id is parsed from an HTTPS remote", "acme/gadget" in out, out)
        plain = sb.repo("plain-dir")
        _, out, _ = sb.run("report", project=plain)
        check("a directory without git falls back to its path as the id", str(plain) in out, out)

        # ── budget ──
        rc, out, _ = sb.run("budget", "25", project=proj)
        check("budget 25 is saved for the project", rc == 0 and sb.state()["projects"][pid]["budget"] == 25, out)
        _, out, _ = sb.run("budget", "abc", project=proj)
        check("a non-numeric budget prints usage and keeps the old budget",
              "Usage:" in out and "$25.00" in out and sb.state()["projects"][pid]["budget"] == 25, out)
        _, out, _ = sb.run("budget", "-5", project=proj)
        check("a negative budget is refused", "Usage:" in out and sb.state()["projects"][pid]["budget"] == 25, out)
        _, out, _ = sb.run("budget", project=proj)
        check("budget with no amount shows the current budget", "Current budget" in out and "$25.00" in out, out)

        # ── on / off ──
        _, out, _ = sb.run("on", project=proj)
        check("on when already on says so", "already on" in out, out)
        sb.run("off", project=proj)
        check("off pauses tracking in state.json", sb.state()["projects"][pid]["enabled"] is False)

        tdir = sb.home / ".claude" / "projects" / "p"
        tdir.mkdir()
        t1 = tdir / "s1.jsonl"
        t1.write_text("\n".join([
            json.dumps({"type": "user", "message": {"content": "hi"}}),
            assistant("m1", "claude-opus-4-5", 1000, 500, 2000, 10000, ts="2026-12-01T10:00:00Z"),
            assistant("m1", "claude-opus-4-5", 1000, 500, 2000, 10000, ts="2026-12-01T10:00:00Z"),  # streamed duplicate
            "{not json",
            assistant("m2", "claude-sonnet-4-5", 3000, 800, ts="2026-12-01T10:30:00Z"),
            assistant("m3", "claude-haiku-4-5", 5000, 100, session="SUB", ts="2026-12-01T11:00:00Z"),
            json.dumps({"type": "assistant", "message": {"id": "m4", "model": "x"}}),  # no usage
        ]) + "\n")
        rc, out, _ = stop_hook(sb, t1, proj)
        check("log while paused approves and writes nothing", rc == 0 and out == '{"decision":"approve"}'
              and sb.log_entries(pid) is None, out)
        _, out, _ = sb.run("on", project=proj)
        check("on resumes tracking", "resumed" in out and sb.state()["projects"][pid]["enabled"] is True, out)

        # ── log ──
        rc, out, _ = stop_hook(sb, t1, proj)
        entries = sb.log_entries(pid) or []
        check("log approves the stop", rc == 0 and out == '{"decision":"approve"}', out)
        check("log writes one entry per unique assistant message", len(entries) == 3, entries)
        check("log maps model ids to tiers", [e["model"] for e in entries] == ["opus", "sonnet", "haiku"], entries)
        check("log records token counts", entries and entries[0]["input"] == 1000 and entries[0]["cacheRead"] == 10000, entries)
        check("log marks other-session messages as sub-agent calls",
              [e["isSubagent"] for e in entries] == [False, False, True], entries)
        check("log records the git user name", entries and entries[0]["user"] == "Test User", entries)

        stop_hook(sb, t1, proj)
        check("a second stop with no new lines adds nothing", len(sb.log_entries(pid)) == 3)
        with open(t1, "a") as h:
            h.write(assistant("m5", "claude-opus-4-5", 10, 10, ts="2026-12-01T12:00:00Z") + "\n")
        stop_hook(sb, t1, proj)
        entries = sb.log_entries(pid)
        check("only lines added since the last stop are logged", len(entries) == 4 and entries[-1]["input"] == 10, entries)

        t2 = tdir / "s2.jsonl"
        t2.write_text(assistant("n1", "claude-sonnet-4-5", 7, 7, session="S2") + "\n")
        stop_hook(sb, t2, proj, session="S2")
        entries = sb.log_entries(pid)
        check("a new session's transcript in the same project is logged from its start",
              len(entries) == 5 and entries[-1]["input"] == 7, entries)
        with open(t1, "a") as h:
            h.write(assistant("m6", "claude-opus-4-5", 20, 20, ts="2026-12-01T12:30:00Z") + "\n")
        stop_hook(sb, t1, proj)
        entries = sb.log_entries(pid)
        check("returning to the first session logs only its new lines",
              len(entries) == 6 and entries[-1]["input"] == 20, entries)

        outside = sb.tmp / "outside.jsonl"
        outside.write_text(assistant("x1", "claude-opus-4-5", 1, 1) + "\n")
        rc, out, _ = stop_hook(sb, outside, proj)
        check("a transcript outside ~/.claude is ignored", rc == 0 and len(sb.log_entries(pid)) == 6)
        evil = sb.home / ".claude-evil"
        evil.mkdir()
        (evil / "t.jsonl").write_text(assistant("x2", "claude-opus-4-5", 1, 1) + "\n")
        stop_hook(sb, evil / "t.jsonl", proj)
        check("a sibling dir that only shares the ~/.claude prefix is ignored", len(sb.log_entries(pid)) == 6)
        rc, out, _ = sb.run("log", stdin="this is not json")
        check("bad hook input still approves and exits 0", rc == 0 and out == '{"decision":"approve"}', out)
        rc, out, _ = stop_hook(sb, sb.home / ".claude" / "missing.jsonl", proj)
        check("a missing transcript still approves", rc == 0 and out == '{"decision":"approve"}', out)

        # ── report ──
        expected = (cost("opus", 1000, 500, 2000, 10000) + cost("sonnet", 3000, 800) + cost("haiku", 5000, 100)
                    + cost("opus", 10, 10) + cost("sonnet", 7, 7) + cost("opus", 20, 20))
        rc, out, _ = sb.run("report", project=proj)
        total = re.search(r"^\s*Total\s.*\$(\d+\.\d\d)", out, re.M)
        check("report total matches the model-rate arithmetic",
              rc == 0 and total and total.group(1) == f"{expected:.2f}", f"{total and total.group(1)} vs {expected:.2f}")
        check("report has a row per model tier", all(re.search(rf"^\s*{t}\s", out, re.M) for t in ("opus", "sonnet", "haiku")), out)
        check("report counts sub-agent calls", "1 sub-agent calls" in out, out)
        check("report is under a $25 budget", "Under budget by" in out, out)
        check("report draws the cumulative chart and sparkline", "Cumulative cost" in out and "Spark:" in out and "$/hr" in out, out)
        sb.run("budget", "0.01", project=proj)
        _, out, _ = sb.run("report", project=proj)
        check("report flags spend over budget", "OVER budget by" in out and "100% of budget" in out, out)

        bare = sb.tmp / "bare-plugin"
        bare.mkdir()
        rc, out, err = sb.run("report", project=proj, env={"CLAUDE_PLUGIN_ROOT": str(bare)})
        total = re.search(r"^\s*Total\s.*\$(\d+\.\d\d)", out, re.M)
        check("report falls back to built-in rates and colours when config/ is missing",
              rc == 0 and total and total.group(1) == f"{expected:.2f}", err or out)
        (sb.home / ".claude" / "settings.json").write_text('{"theme": "light"}')
        rc, out, err = sb.run("report", project=proj)
        check("report works with a light theme", rc == 0 and "Cost Report" in out, err)

        # ── projects ──
        sb.run("budget", "100", project=https)
        sb.run("off", project=https)
        rc, out, _ = sb.run("projects", project=proj)
        check("projects lists every tracked project", rc == 0 and pid in out and "acme/gadget" in out and "(2 tracked)" in out, out)
        check("projects shows the grand total", re.search(rf"Grand total\s*│\s*\${expected:.2f}", out) is not None, out)
        check("projects shows paused and over-budget status", "paused" in out and "OVER" in out, out)
        check("projects marks the current project", re.search(r"▸ acme/widget", out) is not None, out)

        # ── reset ──
        rc, out, _ = sb.run("reset", project=proj)
        check("reset clears the project's log", rc == 0 and sb.log_entries(pid) == [], out)
        _, out, _ = sb.run("report", project=proj)
        check("report after reset says no data recorded", "No usage data recorded yet" in out, out)

        # ── misc ──
        rc, out, _ = sb.run("bogus", project=proj)
        check("an unknown command prints usage", rc == 0 and out.startswith("Usage:"), out)
        empty = Sandbox(Path(tmp) / "e") if (Path(tmp) / "e").mkdir() is None else None
        rc, out, _ = empty.run("projects", project=proj)
        check("projects with no state says none tracked", rc == 0 and "No projects tracked yet" in out, out)

        # state.json from before per-transcript offsets: lastOffset is used once, not re-logged
        empty.logs.mkdir()
        (empty.logs / "state.json").write_text(json.dumps(
            {"projects": {pid: {"enabled": True, "budget": 10, "lastOffset": 1}}}))
        old = empty.home / ".claude" / "projects" / "old.jsonl"
        old.write_text(assistant("o1", "claude-opus-4-5", 1, 1) + "\n" + assistant("o2", "claude-opus-4-5", 2, 2) + "\n")
        stop_hook(empty, old, proj)
        got = empty.log_entries(pid) or []
        check("legacy lastOffset is honoured for the session in progress", [e["input"] for e in got] == [2], got)

        # ── day: one local day's cost per log, read-only ──
        dl = Path(tmp) / "daylogs"; dl.mkdir()
        sy = {"TZ": "Australia/Sydney", "CLAUDE_COST_LOG_DIR": str(dl)}
        ms = lambda iso: int(__import__("datetime").datetime.fromisoformat(iso).timestamp() * 1000)
        (dl / "acme_a.jsonl").write_text("".join(json.dumps(x) + "\n" for x in (
            {"ts": ms("2026-12-07T23:59:59+11:00"), "model": "opus", "input": 1000, "output": 0},
            {"ts": ms("2026-12-08T00:00:00+11:00"), "model": "opus", "input": 1000, "output": 10},
            {"ts": ms("2026-12-08T23:59:59+11:00"), "model": "sonnet", "input": 0, "output": 100, "cacheRead": 5000})) + "not json\n")
        (dl / "acme_b.jsonl").write_text(json.dumps({"ts": ms("2026-12-09T00:00:00+11:00"), "model": "haiku", "input": 9}) + "\n")
        rc, out, _ = sb.run("day", "2026-12-08", env=sy)
        d = json.loads(out)
        want = cost("opus", 1000, 10) + cost("sonnet", 0, 100, 0, 5000)
        check("day: only that local day's entries, priced by model", rc == 0 and list(d["logs"]) == ["acme_a.jsonl"]
              and d["logs"]["acme_a.jsonl"]["entries"] == 2 and abs(d["total"] - want) < 1e-12, out)
        check("day: each log names the lines it came from", d["logs"]["acme_a.jsonl"]["lines"] == [2, 3], out)
        before = {f.name: f.read_text() for f in dl.iterdir()}
        rc, out, err = sb.run("day", "8 Dec", env=sy)
        check("day: a bad date prints usage and exits 2; no file is changed", rc == 2 and "Usage" in err
              and before == {f.name: f.read_text() for f in dl.iterdir()}, err)

    print(f"\n{'FAIL' if FAILS else 'PASS'}: test_cost.py, {len(FAILS)} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    if not shutil.which("node"):
        print("FAIL node is not installed")
        sys.exit(1)
    sys.exit(main())
