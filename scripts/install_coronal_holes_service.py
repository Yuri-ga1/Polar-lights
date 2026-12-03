"""Render and install the user service with paths from this checkout and Conda."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "deploy" / "coronal-holes.service.in"


def main():
    environments = json.loads(subprocess.check_output(["conda", "env", "list", "--json"], text=True))
    matches = [Path(path) for path in environments["envs"] if Path(path).name == "polar-lights"]
    if len(matches) != 1:
        raise RuntimeError("Expected one Conda environment named polar-lights")
    python = matches[0] / "bin" / "python"
    if not python.is_file():
        raise RuntimeError(f"Conda Python does not exist: {python}")
    if any(char.isspace() for char in str(ROOT) + str(python)):
        raise RuntimeError("This installer requires paths without whitespace")
    unit = TEMPLATE.read_text(encoding="utf-8")
    unit = unit.replace("@PROJECT_ROOT@", str(ROOT)).replace("@CONDA_PYTHON@", str(python))
    destination = Path.home() / ".config" / "systemd" / "user" / "coronal-holes.service"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(unit, encoding="utf-8")
    print(f"Installed {destination}\nPython: {python}\nProject: {ROOT}")


if __name__ == "__main__":
    main()
