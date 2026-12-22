"""Which parts of a finished build are under a license of the GPL family, and whether THIRD-PARTY.txt names them all.

``build.py`` runs this at its end. By hand, after a build: ``python tools/check_licenses.py``. It reads the lists that
PyInstaller writes into ``build/OpenYuGi/`` (every file in the build and where it came from) and asks the installed
packages for their licenses, so it has to run in the same environment. What a build has depends on the system: on a
Mac, OpenCV brings other libraries than on Windows. So run it for each."""

from __future__ import annotations

import ast
import os
import re
import sys
from importlib import metadata
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
FAMILY = re.compile(r"\b[AL]?GPL|(GNU|Affero|Lesser) .*General Public License", re.IGNORECASE)
# The license itself, not a sentence about it: many texts only say that they go well together with the GPL.
WHOLE_TEXT = re.compile(r"GNU (LESSER |AFFERO |LIBRARY )?GENERAL PUBLIC LICENSE\s+Version", re.IGNORECASE)
LICENSE_FILE = re.compile(r"(^|/)(licen[cs]e|copying|notice)[^/]*$", re.IGNORECASE)
# The same beside the facts of a package; what lies in its folder "licenses" is one whatever its name.
IN_FACTS = re.compile(r"[^/]+\.(dist|egg)-info/(licenses/.+|(licen[cs]e|copying|notice)[^/]*$)", re.IGNORECASE)
# Libraries that come inside a package which itself has another license. By file name, as nothing else says so everywhere.
LIBRARIES = {
    "FFmpeg": r"(lib)?(av(codec|format|util|filter|device)|sw(scale|resample)|postproc)\b|opencv_videoio_ffmpeg",
    "x264": r"(lib)?x264", "x265": r"(lib)?x265", "Qt": r"(lib)?Qt\d", "GEOS": r"(lib)?geos",
    "libgfortran": r"(lib)?gfortran", "libgcc": r"libgcc_s|libstdc\+\+", "libgomp": r"libgomp", "libquadmath": r"(lib)?quadmath",
    "LAME": r"(lib)?mp3lame", "GnuTLS": r"(lib)?gnutls", "Nettle": r"(lib)?(nettle|hogweed)", "GMP": r"(lib)?gmp\b",
    "Libidn2": r"(lib)?idn2", "libunistring": r"(lib)?unistring", "libintl": r"(lib)?intl\b", "libtasn1": r"(lib)?tasn1",
    "libbluray": r"(lib)?bluray", "libsoxr": r"(lib)?soxr", "libssh": r"(lib)?ssh\b", "aribb24": r"(lib)?aribb24",
    "libheif": r"(lib)?heif", "libde265": r"(lib)?de265", "FriBidi": r"(lib)?fribidi", "Readline": r"(lib)?readline",
}
SHARED = re.compile(r"\.(so|dylib|dll|pyd)\b", re.IGNORECASE)


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _strings(item)


def files_of(build: Path) -> Set[str]:
    """The files that PyInstaller has put into the build, as they are on this computer."""
    lists = [path for path in build.glob("*.toc") if path.name.startswith(("Analysis", "PYZ", "COLLECT"))]
    if not lists:
        raise SystemExit(f"No lists of a build in {build}. Run python build.py first.")
    return {os.path.realpath(text) for path in lists for text in _strings(ast.literal_eval(path.read_text(encoding="utf-8")))
            if os.path.isabs(text) and os.path.isfile(text)}


def needed_packages(requirements: Path = ROOT / "requirements.txt") -> List[str]:
    """Every installed package that ``requirements.txt`` brings along, with what those need themselves."""
    from packaging.requirements import Requirement  # comes with PyInstaller

    lines = (line.split(" #")[0].strip() for line in requirements.read_text(encoding="utf-8").splitlines())
    waiting = [Requirement(line) for line in lines if line and not line.startswith(("#", "-"))]
    found: Dict[str, str] = {}
    seen: Set[Tuple[str, str]] = set()
    while waiting:
        wanted = waiting.pop()
        try:
            package = metadata.distribution(wanted.name)
        except metadata.PackageNotFoundError:
            print(f"Not installed, so not in the build: {wanted.name}", file=sys.stderr)  # mostly: only for another system
            continue
        name = package.metadata["Name"]
        found[name.lower()] = name
        for extra in {"", *wanted.extras}:
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            for needs in map(Requirement, package.requires or []):
                if needs.marker is None or needs.marker.evaluate({"extra": extra}):
                    waiting.append(needs)
    return sorted(found.values(), key=str.lower)


def without_text(names: Iterable[str]) -> List[str]:
    """Those whose own folder of facts, the one that goes into the build, has no license text."""
    def has_text(package: metadata.Distribution) -> bool:
        return any(IN_FACTS.match(file.as_posix()) and _read(package.locate_file(file)).strip() for file in package.files or [])

    return [name for name in names if not has_text(metadata.distribution(name))]


def _is_family(package: metadata.Distribution) -> bool:
    about = package.metadata
    said = [about.get("License-Expression") or "", *(about.get("License") or "").splitlines()[:1],
            *(name for name in about.get_all("Classifier") or [] if name.startswith("License ::"))]
    if any(FAMILY.search(text) for text in said):
        return True
    return any(WHOLE_TEXT.search(_read(package.locate_file(file))) for file in package.files or []
               if LICENSE_FILE.search(str(file)) and "/_vendor/" not in f"/{file}")


def _read(path: object) -> str:
    try:
        return Path(str(path)).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def found_in(files: Iterable[str], packages: Iterable[metadata.Distribution]) -> Dict[str, str]:
    """Name of each part under such a license, and a file or package that shows it."""
    files = set(files)
    found = {name: path for path in sorted(files) if SHARED.search(os.path.basename(path))
             for name, pattern in LIBRARIES.items() if re.match(pattern, os.path.basename(path), re.IGNORECASE)}
    if inner := next((path for path in files if "/_vendor/autocommand/" in path.replace(os.sep, "/")), None):
        found["autocommand"] = inner  # a part of setuptools
    for package in packages:
        mine = {os.path.realpath(package.locate_file(file)) for file in package.files or []}
        if mine & files and _is_family(package):
            found[package.metadata["Name"]] = f"{package.metadata['Name']} {package.version}"
    return found


def unnamed(found: Dict[str, str], text: str) -> Dict[str, str]:
    return {name: why for name, why in sorted(found.items()) if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.IGNORECASE)}


def main(build: Path = ROOT / "build" / "OpenYuGi", third_party: Path = ROOT / "THIRD-PARTY.txt") -> int:
    found = found_in(files_of(build), metadata.distributions())
    print("Under a license of the GPL family in this build:", ", ".join(sorted(found)) or "nothing")
    missing = unnamed(found, third_party.read_text(encoding="utf-8"))
    for name, why in missing.items():
        print(f"THIRD-PARTY.txt does not name {name} ({why})", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
