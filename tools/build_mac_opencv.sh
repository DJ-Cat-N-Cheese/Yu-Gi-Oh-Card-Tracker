#!/bin/bash
# Keep the package name that docTR depends on, but build without video backends.
set -eu
test "$(uname -m)" = arm64
python -m pip install 'numpy<2' 'setuptools<70' 'wheel<0.44' 'cmake<4' 'scikit-build==0.18.1' ninja
export CMAKE_BUILD_PARALLEL_LEVEL=3
export CMAKE_ARGS="-DWITH_FFMPEG=OFF -DWITH_AVFOUNDATION=OFF -DWITH_GSTREAMER=OFF -DWITH_1394=OFF -DWITH_OPENEXR=OFF"
python -m pip wheel --no-build-isolation --no-cache-dir --no-deps --no-binary opencv-python \
    --wheel-dir mac-wheels opencv-python==4.9.0.80
