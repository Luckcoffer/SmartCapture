#!/data/data/com.termux/files/usr/bin/bash
set -eu
cd "$HOME/filming_robot_yolo"
lib="$PWD/deps/local$PREFIX/lib"
export LD_LIBRARY_PATH="$lib:$PREFIX/lib" PYTHONPATH="$lib/python3.14/site-packages:$HOME/minicam"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2
exec python3 -u dual_debug.py "$@"
