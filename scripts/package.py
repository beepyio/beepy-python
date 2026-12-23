# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Joystery Ltd
"""Builds the package as it ships and looks at what is in it: `python scripts/package.py <folder> [<version>]`.

It fails when a file is missing or too many, or when the package has another version than the one that was asked for.
"""

import runpy
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
SOURCE = ROOT / "src"
# Read from the file: the package itself need not be installed to be built.
VERSION: str = runpy.run_path(str(SOURCE / "beepyio" / "_version.py"))["__version__"]


def _expected() -> tuple[set[str], set[str]]:
    """The files of the wheel and of the sdist."""
    code = {path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*.py")} | {"beepyio/py.typed"}
    about = {f"beepyio-{VERSION}.dist-info/{name}" for name in ("METADATA", "RECORD", "WHEEL", "licenses/LICENSE")}
    beside = {"LICENSE", "PKG-INFO", "README.md", "pyproject.toml", ".gitignore"}
    return code | about, {f"beepyio-{VERSION}/{name}" for name in beside | {f"src/{name}" for name in code}}


def _compare(file: Path, names: set[str], expected: set[str]) -> None:
    if names != expected:
        sys.exit(f"{file.name}: too many {sorted(names - expected)}, missing {sorted(expected - names)}")


def main(folder: Path, version: str) -> None:
    """Builds into `folder`, which has to be new or empty."""
    if version != VERSION:
        sys.exit(f"the package has the version {VERSION}, asked for was {version}")
    if folder.exists() and any(folder.iterdir()):
        sys.exit(f"{folder} is not empty")
    # Without isolation: the build tool is the one in uv.lock, not the newest one of the day.
    build = [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(folder), str(ROOT)]
    subprocess.run(build, check=True, stdout=subprocess.DEVNULL)  # noqa: S603
    wheel, sdist = folder / f"beepyio-{version}-py3-none-any.whl", folder / f"beepyio-{version}.tar.gz"
    _compare(folder, {path.name for path in folder.iterdir()}, {wheel.name, sdist.name})
    in_wheel, in_sdist = _expected()
    with zipfile.ZipFile(wheel) as archive:
        _compare(wheel, set(archive.namelist()), in_wheel)
    with tarfile.open(sdist) as archive:
        _compare(sdist, {member.name for member in archive if member.isfile()}, in_sdist)
    subprocess.run([sys.executable, "-m", "twine", "check", "--strict", str(wheel), str(sdist)], check=True)  # noqa: S603
    print(f"beepyio {version}: {wheel.name} with {len(in_wheel)} files, {sdist.name} with {len(in_sdist)}")  # noqa: T201


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2] if len(sys.argv) > 2 else VERSION)
