import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import PyInstaller.__main__

from tools.check_licenses import main as check_licenses, needed_packages, without_text

logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

# The built web app; src/web/pages.py looks for it beside itself.
web_app = Path('src/web/dist')
if not (web_app / 'index.html').is_file():
    sys.exit('The web app is not built. Run "npm ci --ignore-scripts" and "npm run build" in web/ first.')

# Nearly every license wants its text beside the part (THIRD-PARTY.txt). PyInstaller leaves these files out by itself.
packages = [*needed_packages(), "pyinstaller"]  # include the bootloader license and exception
licenses = [f'--copy-metadata={name}' for name in packages]

native = []
if sys.platform == "darwin":
    source, folder = "text_reader", "src/services/scanner/core"
    helper = Path("build") / source
    helper.parent.mkdir(exist_ok=True)
    subprocess.run(["xcrun", "swiftc", "-O", f"{folder}/{source}.swift", "-o", str(helper)], check=True)
    native.append(f"--add-binary={helper}{os.pathsep}{folder}")

logger.info('Starting PyInstaller build for OpenYuGi')
PyInstaller.__main__.run([
    'main.py',
    '--name=OpenYuGi',
    '--onedir',
    # Do not use windowed mode: the console shows the address and the log, and closing it stops the server
    '--console',
    '--hidden-import=src.services.scanner.core.engine',  # scan_core loads the engine by name
    '--collect-data=doctr',
    # torchvision loads its stable extensions by name. Older hooks only ask for _C and image.
    '--hidden-import=torchvision._C_stable',
    '--hidden-import=torchvision.image_stable',
    '--exclude-module=readline',  # no interactive Python shell in the desktop app
    f'--add-data={web_app}{os.pathsep}{web_app.as_posix()}',
    f'--add-data=THIRD-PARTY.txt{os.pathsep}.',
    f'--add-data=LICENSE{os.pathsep}.',
    *licenses,
    *native,
    '--clean',
    '--noconfirm',
])


def give_python_its_own_openssl(folder: Path) -> None:
    """OpenCV brings an OpenSSL under the same file name, often older than Python's, and PyInstaller uses that one for
    both: the app then ends at the start with "Symbol not found". OpenCV keeps its own beside itself."""
    import _ssl

    if not hasattr(_ssl, "__file__"):
        return  # built into Python
    linked = subprocess.run(["otool", "-L", _ssl.__file__], check=True, capture_output=True, text=True).stdout
    libraries = [Path(name) for name in re.findall(r"^\s+(/\S+/lib(?:ssl|crypto)\.\S*dylib) ", linked, re.M)]
    for library in libraries:
        packed = folder / library.name
        if not packed.is_symlink():
            continue
        packed.unlink()
        shutil.copy(library.resolve(), packed)
        packed.chmod(0o755)
        needs = subprocess.run(["otool", "-L", str(packed)], check=True, capture_output=True, text=True).stdout
        renamed = [part for name in re.findall(r"^\s+(/\S+/lib(?:ssl|crypto)\.\S*dylib) ", needs, re.M)
                   for part in ("-change", name, f"@rpath/{Path(name).name}")]
        subprocess.run(["install_name_tool", "-id", f"@rpath/{packed.name}", *renamed, str(packed)], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", str(packed)], check=True)
        logger.info("%s is the one of Python", packed.name)


if sys.platform == "darwin":
    give_python_its_own_openssl(Path("dist/OpenYuGi/_internal"))
logger.info('PyInstaller build completed successfully')
for name in without_text(packages):
    logger.warning('%s comes without a license text. Put its text into THIRD-PARTY.txt before you give the build to anybody.', name)
if check_licenses():
    sys.exit('THIRD-PARTY.txt does not name every part under the GPL or LGPL in this build. Complete it before you give the build to anybody.')
