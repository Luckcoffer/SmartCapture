"""Extract the reviewed MiniCam client from the team repository without switching branches."""
import hashlib
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1]
commit = "37b8ec26cb0395eb547bdfeb42109bd20b175ab9"
expected = "561509bd9abfe75f0d5a78ea171137260bf5f430"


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
