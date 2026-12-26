"""Extract the reviewed MiniCam client from the team repository without switching branches."""
import hashlib
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1]
commit = "a375450a4327c0eeda35fc7bd0ca7dc28ced3e4c"
expected = "3c08a83e973234067d145d45cdbf94b4f1c88cf3"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=root)


if __name__ == "__main__":
    try:
        data = git("show", commit + ":minicam_lib.py")
    except subprocess.CalledProcessError:
        git("fetch", "--no-tags", "origin", commit)
        data = git("show", commit + ":minicam_lib.py")
    if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() != expected:
        raise SystemExit("Unexpected minicam_lib.py revision")
    target = root / "tmp/minicam/minicam_lib.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    print(target)
