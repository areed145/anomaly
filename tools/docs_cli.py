"""Capture real command-line runs as terminal screenshots (SVG) for the docs.

Run from the repository root:  python tools/docs_cli.py   (or  python tools/docs_cli.py assets  for the
onboarding and registry captures only, or  python tools/docs_cli.py view  for the terminal charts and help)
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
        env = {**os.environ, "COLUMNS": str(width), "PYTHONWARNINGS": "ignore", "FORCE_COLOR": "1",
               "TERM": "xterm-256color", "COLORTERM": "truecolor"}
        env.pop("NO_COLOR", None)
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, env=env, timeout=900)
        lines = (r.stdout + r.stderr).rstrip("\n").splitlines()
        lines = [ln for ln in lines if "findfont" not in ln and "Warning" not in ln]
        if len(lines) > max_lines:
            lines = lines[: max_lines - 1] + [f"… ({len(lines) - max_lines + 1} more lines)"]
        for ln in lines:
            txt = Text.from_ansi(ln, style="#f3f1ee")
            txt.truncate(width)
            con.print(txt, soft_wrap=False)
        con.print()
    OUT.mkdir(parents=True, exist_ok=True)
    svg = con.export_svg(title=title, theme=THEME)
    # no web fonts: use the site's code font where installed, else the system monospace
    svg = re.sub(r"@font-face \{.*?\}\s*", "", svg, flags=re.S)
    svg = svg.replace("Fira Code, monospace", "JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace")
    svg = svg.replace("font-family: arial", "font-family: DM Sans, system-ui, sans-serif")
    (OUT / f"{name}.svg").write_text(svg)
    print("wrote", name)


def assets(work: Path):
    """Onboarding and the asset registry, on the ESP pad (with its AF hierarchy) and the compressor station."""
    from sigint.scenarios import compressor_station, esp_wells

    e = esp_wells()
    d = e.data
    d.index.name = "timestamp"
    d.loc[:"2026-01-26"].to_csv(work / "esp_history.csv")
    d.loc["2026-01-26":].to_csv(work / "esp_new.csv")
    e.hierarchy().to_csv(work / "esp_af.csv", index=False)
    c = compressor_station().data
    c.index.name = "timestamp"
    c.iloc[: len(c) // 2].to_csv(work / "station.csv")
    shot("onboard", "sigint onboard",
         ["sigint onboard esp_history.csv --hierarchy esp_af.csv", "sigint onboard station.csv"], work, max_lines=60)
    shot("assets", "sigint assets",
         ["sigint assets run esp_new.csv", "sigint assets list"], work, max_lines=60)
    shot("asset-show", "sigint assets show", ["sigint assets show U1"], work, max_lines=60)


def view(work: Path):
    """Terminal charts from `sigint view` on the compressor export (needs compressor.csv in work)."""
    pca = "--detector pca --train-fraction 0.3"
    shot("view", "sigint view", [f"sigint view compressor.csv -t exh_t_left,lube_oil_p {pca} --scores --height 8"],
         work, max_lines=70)
    shot("view-overview", "sigint view --overview", [f"sigint view compressor.csv --overview {pca} --no-events"],
         work, max_lines=40)
    shot("view-overlay", "sigint view --overlay",
         [f"sigint view compressor.csv -t 'exh_t_*,lube_oil_p' --overlay --normalize {pca} --no-events"], work)
    shot("view-heatmap", "sigint view --heatmap",
         [f"sigint view compressor.csv -t jacket_water_t --heatmap {pca} --no-events"], work)
    shot("view-hist", "sigint view --hist",
         [f"sigint view compressor.csv -t engine_vib --hist {pca} --no-events --width 100"], work)


def main():
    work = Path(tempfile.mkdtemp(prefix="sigint-cli-"))
    sys.path.insert(0, str(ROOT / "src"))
    if sys.argv[1:] == ["assets"]:
        assets(work)
        return
    from sigint.scenarios import three_stage_compressor

    d = three_stage_compressor().data.iloc[:, :12].resample("5min").mean()
    d.index.name = "timestamp"
    d.to_csv(work / "compressor.csv")
    if sys.argv[1:] == ["view"]:
        view(work)
        shot("help", "sigint", ["sigint"], work, max_lines=60)
        return
    d.iloc[:1440].to_csv(work / "monday.csv")
    d.iloc[1440:].to_csv(work / "friday.csv")

    shot("help", "sigint", ["sigint"], work, max_lines=60)
    shot("list", "sigint list", ["sigint list"], work, max_lines=60)
    shot("stability", "sigint stability", ["sigint stability"], work, max_lines=60)
    shot("profile", "sigint profile", ["sigint profile compressor.csv"], work, max_lines=60)
    view(work)
    shot("detect", "sigint detect", ["sigint detect compressor.csv --detector pca --train-fraction 0.3 --out scores.csv",
                                      "head -4 scores.csv"], work)
    shot("incremental", "sigint detect, resumable",
         ["sigint detect monday.csv --detector pca --state sqlite:///state.db --series-id COMP-101",
          "sigint detect friday.csv --state sqlite:///state.db --series-id COMP-101"], work, max_lines=14)
    shot("serve", "sigint serve", ["timeout 6 sigint serve --port 8765 2>&1 | head -6"], work)
    shot("example", "python examples/10_three_stage_compressor.py",
         ["cd examples && python 10_three_stage_compressor.py | tail -24"], ROOT, max_lines=30)
    shot("mcp", "claude mcp add", ["echo 'claude mcp add sigint -- sigint mcp'", "sigint mcp --help"], work)


if __name__ == "__main__":
    main()
