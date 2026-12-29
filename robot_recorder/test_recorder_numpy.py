"""Exercise the standalone recorder's NumPy choice without importing ROS."""
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize(("local_version", "local_cv", "apt_numpy", "expected"), [
    ("2.2.6", False, True, "1.21.5"),  # G202
    ("2.2.6", True, True, "2.2.6"),   # G203
    ("1.26.4", False, True, "1.26.4"),
    ("2.2.6", False, False, "2.2.6"),
])
def test_recorder_numpy(tmp_path, local_version, local_cv, apt_numpy, expected):
    local, apt = tmp_path / "local", tmp_path / "apt"
    local.mkdir()
    apt.mkdir()
    for folder, version in [(local, local_version), (apt, "1.21.5")]:
        if folder == apt and not apt_numpy:
            continue
        (folder / "numpy").mkdir()
        (folder / "numpy/__init__.py").write_text(f"__version__ = {version!r}")
        meta = folder / f"numpy-{version}.dist-info"
        meta.mkdir()
        (meta / "METADATA").write_text(f"Name: numpy\nVersion: {version}\n")
    (apt / "cv2.py").touch()
    if local_cv:
        (local / "cv2.py").touch()
    recorder = Path(__file__).with_name("record_robot_data.py")
    program = """
import runpy, sys
ns = runpy.run_path(sys.argv[1])
sys.path[:0] = sys.argv[2:4]
before = sys.path.copy()
ns['_prefer_distro_numpy_for_opencv'](sys.argv[3])
assert sys.path == before
import numpy
assert numpy.__version__ == sys.argv[4], numpy.__version__
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", program,
                    str(recorder), str(local), str(apt), expected], check=True)
