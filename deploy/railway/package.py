"""Assemble only runtime source files for the private Railway repository."""
import argparse
from pathlib import Path
import runpy
import shutil
import subprocess


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def stage(destination):
    existing = runpy.run_path(str(HERE.parent / "cloud-business/package.py"))["SOURCE_FILES"]
    files = [Path(directory, module + ".py") for directory, modules in existing.items() for module in modules]
    files += [Path("services/control_plane", name + ".py") for name in ("railway", "cloud_dashboard")]
    destination.mkdir(parents=True, exist_ok=False)
    for relative in files:
        source = ROOT / relative
        if source.resolve(strict=True) != source:
            raise ValueError("Unexpected runtime source link")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for name in ("deerflow_stdio.py", "deerflow_operator.py", "deerflow_channel.py"):
        shutil.copyfile(HERE.parent / "cloud-business" / name, destination / name)
    for name in ("Dockerfile", "requirements.txt", "start.py", "railway.toml", "railway_scope.py"):
        shutil.copyfile(HERE / name, destination / name)
    subprocess.run(["node", str(ROOT / "apps/web/build-cloud-dashboard.mjs"),
                    str((destination / "web-dashboard").resolve())], cwd=ROOT / "apps/web", check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    stage(parser.parse_args().destination)
