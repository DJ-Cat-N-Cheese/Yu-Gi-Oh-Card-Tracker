"""THIRD-PARTY.txt has to name every part of a build that is under a license of the GPL family."""
import sys
from importlib import metadata

import pytest

from tools import check_licenses as check


def _package(site, name, license_line, files=(), text=""):
    info = site / f"{name}-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\n{license_line}\n")
    (info / "LICENSE").write_text(text)
    for file in (f"{name}/__init__.py", *files):
        (site / file).parent.mkdir(parents=True, exist_ok=True)
        (site / file).write_text("")
    (info / "RECORD").write_text("".join(f"{file},,\n" for file in (f"{name}/__init__.py", *files, f"{info.name}/LICENSE", f"{info.name}/METADATA")))


def _build(tmp_path, *files):
    build = tmp_path / "build"
    build.mkdir()
    entries = [(file, str(tmp_path / "site" / file), "DATA") for file in files]
    (build / "Analysis-00.toc").write_text(repr(([str(tmp_path / "main.py")], entries)))
    return build


def test_what_is_in_the_build_and_not_named_is_reported(tmp_path, monkeypatch, capsys):
    site = tmp_path / "site"
    _package(site, "free", "License-Expression: MIT", text="It goes well together with the GPLv3.")
    _package(site, "lesser", "License: LGPL-2.1-or-later")
    _package(site, "strong", "Classifier: License :: OSI Approved :: GNU Affero General Public License v3")
    _package(site, "hidden", "License-Expression: BSD-3-Clause", text="and\n GNU LESSER GENERAL PUBLIC LICENSE\n   Version 2.1")
    _package(site, "elsewhere", "License: GPLv3")  # installed, but not in the build
    _package(site, "video", "License: Apache 2.0", files=("video/.dylibs/libavcodec.61.dylib", "video/.dylibs/libx264.164.dylib", "video/avcodec.py"))
    monkeypatch.setattr(sys, "path", [str(site)])
    build = _build(tmp_path, "free/__init__.py", "lesser/__init__.py", "strong/__init__.py", "hidden/__init__.py",
                   "video/__init__.py", "video/.dylibs/libavcodec.61.dylib", "video/.dylibs/libx264.164.dylib")
    found = check.found_in(check.files_of(build), metadata.distributions(path=[str(site)]))
    assert set(found) == {"lesser", "strong", "hidden", "FFmpeg", "x264"}

    text = tmp_path / "THIRD-PARTY.txt"
    text.write_text("lesser, hidden-more, FFmpeg")
    assert set(check.unnamed(found, text.read_text())) == {"strong", "hidden", "x264"}
    monkeypatch.setattr(check.metadata, "distributions", lambda: list(metadata.Distribution.discover(path=[str(site)])))
    assert check.main(build, text) == 1 and "does not name strong (strong 1.0)" in capsys.readouterr().err
    text.write_text("lesser strong hidden FFmpeg x264")
    assert check.main(build, text) == 0


def test_the_list_names_what_the_scanner_brings_on_each_system():
    here = {name: "" for name in check.LIBRARIES if name not in ("libheif", "libde265", "FriBidi", "Readline")}
    assert check.unnamed({**here, "py7zr": "", "opencv-python": "", "shapely": "", "scipy": "", "numpy": "", "pillow": ""},
                         (check.ROOT / "THIRD-PARTY.txt").read_text(encoding="utf-8")) == {}


def test_a_package_without_its_license_text_is_named(tmp_path, monkeypatch):
    site = tmp_path / "site"
    _package(site, "whole", "License: MIT", text="Permission is granted")
    _package(site, "empty", "License: MIT")
    _package(site, "inside", "License: MIT", files=("inside/LICENSE",))  # its code folder is not where the build looks
    (site / "inside" / "LICENSE").write_text("Permission is granted")
    _package(site, "bare", "License: MIT", text="gone")
    (site / "bare-1.0.dist-info" / "LICENSE").unlink()
    _package(site, "folder", "License: MIT", files=("folder-1.0.dist-info/licenses/TEXTS/MIT.txt",))
    (site / "folder-1.0.dist-info/licenses/TEXTS/MIT.txt").write_text("Permission is granted")
    monkeypatch.setattr(sys, "path", [str(site)])
    assert check.without_text(["bare", "empty", "folder", "inside", "whole"]) == ["bare", "empty", "inside"]


def test_every_package_that_comes_along_is_found(tmp_path, capsys):
    pytest.importorskip("packaging")
    wanted = tmp_path / "requirements.txt"
    wanted.write_text("# A server\nfastapi==1  # with its parts\n--extra-index-url https://example.com/\nnot-installed-here>=2\n", encoding="utf-8")

    found = check.needed_packages(wanted)

    assert {"fastapi", "starlette", "pydantic"} <= {name.lower() for name in found}
    assert "Not installed, so not in the build: not-installed-here" in capsys.readouterr().err
    assert "not-installed-here" not in found and "pytest" not in found
