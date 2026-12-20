import logging
import os
import subprocess
import sys
from pathlib import Path

import nicegui
import PyInstaller.__main__

logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

# Get the path to nicegui so we can include its static assets
nicegui_dir = Path(nicegui.__file__).parent

native = []
if sys.platform == "darwin":
    helper = Path("build/vision_reader")
    helper.parent.mkdir(exist_ok=True)
    subprocess.run(["xcrun", "swiftc", "-O", "src/services/scanner/vision_reader.swift",
                    "-o", str(helper)], check=True)
    native.append(f"--add-binary={helper}{os.pathsep}src/services/scanner")

logger.info('Starting PyInstaller build for OpenYuGi')
PyInstaller.__main__.run([
    'main.py',
    '--name=OpenYuGi',
    '--onedir',
    # Do not use windowed mode since we want NiceGUI to launch the browser and show logs
    '--console',
    f'--add-data={nicegui_dir}{os.pathsep}nicegui',
    *native,
    '--clean',
    '--noconfirm',
])
logger.info('PyInstaller build completed successfully')
