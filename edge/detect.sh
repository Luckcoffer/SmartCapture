#!/data/data/com.termux/files/usr/bin/bash
set -eu
cd "$HOME/filming_robot_yolo"
# 自动停止旧实例，避免重复启动时出现 Address already in use (8091)
if pgrep -f '[d]ual_phone\.py' >/dev/null 2>&1; then
    pkill -f '[d]ual_phone\.py' || true
    sleep 0.4
fi
lib="$PWD/deps/local$PREFIX/lib"
export LD_LIBRARY_PATH="$lib:$PREFIX/lib" PYTHONPATH="$lib/python3.14/site-packages:$HOME/minicam"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2
exec python3 -u dual_phone.py "$@"
