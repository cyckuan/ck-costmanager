#!/usr/bin/env python3
"""Tests for assets/generate-screenshot.js and assets/generate-projects-screenshot.js.

Each script is copied into a temp dir with a fake `canvas` module beside it, so it runs
without the native canvas build, without fonts and without overwriting the committed PNGs.
The fake records every draw call; the checks look at what was drawn and written.
Prints one `ok  <name>` or `FAIL <name>` line per check; exits 1 if any check fails.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAILS = []

FAKE_CANVAS = r"""
'use strict';
const fs = require('fs');
const calls = { fonts: [], canvases: [], text: [], arcs: 0, strokes: 0 };
const mode = process.env.FAKE_CANVAS_MODE || '';
function registerFont(file, opts) {
  if (mode === 'missing-font') throw new Error('Could not load font ' + file);
  calls.fonts.push({ file, opts });
}
function createCanvas(w, h) {
  const cv = { w, h };
  calls.canvases.push(cv);
  const ctx = {
    font: '', fillStyle: '', strokeStyle: '', lineWidth: 1,
    measureText: (t) => ({ width: [...String(t)].length * 8 }),
    fillText: (t, x, y) => calls.text.push({ t, x, y, color: ctx.fillStyle, font: ctx.font }),
    fillRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, setLineDash() {}, fill() {},
    arc() { calls.arcs++; }, stroke() { calls.strokes++; },
  };
  cv.getContext = () => ctx;
  cv.toBuffer = (type) => Buffer.from('FAKEPNG:' + type);
  return cv;
}
process.on('exit', () => {
  if (process.env.FAKE_CANVAS_OUT) fs.writeFileSync(process.env.FAKE_CANVAS_OUT, JSON.stringify(calls));
});
module.exports = { createCanvas, registerFont };
"""


def check(name, cond, detail=""):
    if cond:
        print(f"ok  {name}")
    else:
        FAILS.append(name)
        print(f"FAIL {name}" + (f" — {str(detail)[:600]}" if detail else ""))


def run_script(tmp, script, mode=""):
    work = Path(tmp) / script.replace(".js", "") / (mode or "normal")
    (work / "node_modules" / "canvas").mkdir(parents=True)
    (work / "node_modules" / "canvas" / "index.js").write_text(FAKE_CANVAS)
    shutil.copy(ROOT / "assets" / script, work / script)
    home = work / "home"
    home.mkdir()
    rec = work / "calls.json"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
           "FAKE_CANVAS_OUT": str(rec), "FAKE_CANVAS_MODE": mode}
    r = subprocess.run(["node", script], cwd=work, env=env, capture_output=True, text=True, timeout=30)
    calls = json.loads(rec.read_text()) if rec.exists() else {}
    return r, work, home, calls


def test(tmp, script, png, expect_text, expect_arcs):
    r, work, home, calls = run_script(tmp, script)
    out = work / png
    check(f"{script} exits 0", r.returncode == 0, r.stderr)
    check(f"{script} writes {png} next to itself", out.exists() and out.read_bytes() == b"FAKEPNG:image/png")
    check(f"{script} reports the path and size it wrote", f"Written: {out} (" in r.stdout, r.stdout)
    fonts = calls.get("fonts", [])
    check(f"{script} registers regular and bold JetBrains Mono from $HOME",
          len(fonts) == 2 and all(f["file"].startswith(str(home)) for f in fonts)
          and {f["opts"].get("weight") for f in fonts} == {None, "bold"}, fonts)
    canvases = calls.get("canvases", [])
    final = canvases[-1] if canvases else {}
    check(f"{script} sizes the final canvas to fit its content",
          len(canvases) == 2 and final.get("w", 0) > 300 and final.get("h", 0) > 100, canvases)
    drawn = "".join(t["t"] for t in calls.get("text", []))
    missing = [t for t in expect_text if t not in drawn]
    check(f"{script} draws the expected report text", not missing, missing)
    inside = all(0 <= t["x"] <= final.get("w", 0) and 0 <= t["y"] <= final.get("h", 0) for t in calls.get("text", []))
    check(f"{script} keeps all text inside the canvas", inside)
    if expect_arcs is not None:
        check(f"{script} draws one callout dot and leader line per callout",
              calls.get("arcs") == expect_arcs and calls.get("strokes") == expect_arcs, calls.get("arcs"))
    if script == "generate-screenshot.js":
        ys = sorted(t["y"] for t in calls.get("text", []) if t["font"].startswith("11px"))
        check(f"{script} keeps callout labels at least 16px apart",
              all(b - a >= 16 for a, b in zip(ys, ys[1:])), ys)

    r, work, _, _ = run_script(tmp, script, mode="missing-font")
    check(f"{script} fails loudly and writes nothing when the font is missing",
          r.returncode != 0 and "Could not load font" in r.stderr and not (work / png).exists(), r.stderr)


def main():
    with tempfile.TemporaryDirectory(prefix="ck-cost-assets-") as tmp:
        test(tmp, "generate-screenshot.js", "report-preview.png",
             ["Cost Report", "opus", "sonnet", "haiku", "Total", "Spark:", "budget",
              "Budget threshold line", "Burn rate ($/hr)"], expect_arcs=12)
        test(tmp, "generate-projects-screenshot.js", "projects-preview.png",
             ["All Projects", "(4 tracked)", "Grand total", "$72.97", "OVER"], expect_arcs=None)
    for png in ("report-preview.png", "projects-preview.png"):
        check(f"the committed assets/{png} is untouched by the tests",
              subprocess.run(["git", "-C", str(ROOT), "diff", "--quiet", "--", f"assets/{png}"]).returncode == 0)
    print(f"\n{'FAIL' if FAILS else 'PASS'}: test_assets.py, {len(FAILS)} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    if not shutil.which("node"):
        print("FAIL node is not installed")
        sys.exit(1)
    sys.exit(main())
