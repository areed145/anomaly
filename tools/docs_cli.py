"""Capture real command-line runs as terminal screenshots (SVG) for the docs.

Run from the repository root:  python tools/docs_cli.py
Writes docs/assets/cli/*.svg. Commands run in a scratch directory on a CSV exported from a scenario.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from rich.console import Console
from rich.terminal_theme import TerminalTheme
from rich.text import Text

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "cli"
# Grafana dark grays with the Homelab cyan accent (areed145 dark tokens)
THEME = TerminalTheme(
    (24, 27, 31), (243, 241, 238),
    [(17, 18, 23), (248, 113, 113), (74, 222, 128), (251, 191, 36), (54, 232, 255), (241, 122, 166),
     (79, 194, 142), (243, 241, 238)],
    [(159, 161, 171), (248, 113, 113), (74, 222, 128), (251, 191, 36), (54, 232, 255), (241, 122, 166),
     (79, 194, 142), (255, 255, 255)],
)


def shot(name: str, title: str, commands: list[str], cwd: Path, max_lines: int = 40, width: int = 118):
    con = Console(record=True, width=width, force_terminal=True, color_system="truecolor", file=open(os.devnull, "w"))
    for cmd in commands:
        con.print(Text.assemble(("$ ", "bold #36e8ff"), (cmd, "bold #f3f1ee")))
        env = {**os.environ, "COLUMNS": str(width), "PYTHONWARNINGS": "ignore"}
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, env=env, timeout=900)
        lines = (r.stdout + r.stderr).rstrip("\n").splitlines()
        lines = [ln for ln in lines if "findfont" not in ln and "Warning" not in ln]
        if len(lines) > max_lines:
            lines = lines[: max_lines - 1] + [f"… ({len(lines) - max_lines + 1} more lines)"]
        for ln in lines:
            con.print(Text(ln[:width], style="#f3f1ee"), soft_wrap=False)
        con.print()
    OUT.mkdir(parents=True, exist_ok=True)
    svg = con.export_svg(title=title, theme=THEME)
    # no web fonts: use the site's code font where installed, else the system monospace
    svg = re.sub(r"@font-face \{.*?\}\s*", "", svg, flags=re.S)
    svg = svg.replace("Fira Code, monospace", "JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace")
    svg = svg.replace("font-family: arial", "font-family: DM Sans, system-ui, sans-serif")
    (OUT / f"{name}.svg").write_text(svg)
    print("wrote", name)


def main():
    work = Path(tempfile.mkdtemp(prefix="anomaly-cli-"))
    sys.path.insert(0, str(ROOT / "src"))
    from anomaly.scenarios import three_stage_compressor

    d = three_stage_compressor().data.iloc[:, :12].resample("5min").mean()
    d.index.name = "timestamp"
    d.to_csv(work / "compressor.csv")
    d.iloc[:1440].to_csv(work / "monday.csv")
    d.iloc[1440:].to_csv(work / "friday.csv")

    shot("help", "anomaly --help", ["anomaly --help"], work)
    shot("list", "anomaly list", ["anomaly list"], work)
    shot("profile", "anomaly profile", ["anomaly profile compressor.csv | head -24"], work)
    shot("detect", "anomaly detect", ["anomaly detect compressor.csv --detector pca --train-fraction 0.5 --out scores.csv",
                                      "head -4 scores.csv"], work)
    shot("incremental", "anomaly detect, resumable",
         ["anomaly detect monday.csv --detector pca --state sqlite:///state.db --series-id COMP-101",
          "anomaly detect friday.csv --state sqlite:///state.db --series-id COMP-101"], work, max_lines=14)
    shot("serve", "anomaly serve", ["timeout 6 anomaly serve --port 8765 2>&1 | head -6"], work)
    shot("example", "python examples/10_three_stage_compressor.py",
         ["cd examples && python 10_three_stage_compressor.py | tail -24"], ROOT, max_lines=30)
    shot("mcp", "claude mcp add", ["echo 'claude mcp add anomaly -- anomaly mcp'", "anomaly mcp --help"], work)


if __name__ == "__main__":
    main()
