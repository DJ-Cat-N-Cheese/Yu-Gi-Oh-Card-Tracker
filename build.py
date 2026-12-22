import logging
import os
import subprocess
import sys
from pathlib import Path

import PyInstaller.__main__

logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

# The built web app; src/web/pages.py looks for it beside itself.
web_app = Path('src/web/dist')
if not (web_app / 'index.html').is_file():
    sys.exit('The web app is not built. Run "npm ci --ignore-scripts" and "npm run build" in web/ first.')

# Under the LGPL, which wants its text beside them; see THIRD-PARTY.txt.
licenses = [f'--copy-metadata={name}' for name in ('py7zr', 'pyppmd', 'pybcj', 'inflate64', 'multivolumefile')]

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
    f'--add-data={web_app}{os.pathsep}{web_app.as_posix()}',
    f'--add-data=THIRD-PARTY.txt{os.pathsep}.',
    f'--add-data=LICENSE{os.pathsep}.',
    *licenses,
    *native,
    '--clean',
    '--noconfirm',
])
logger.info('PyInstaller build completed successfully')
