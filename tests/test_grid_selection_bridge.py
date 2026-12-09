import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_java_grid_selection_preserves_exact_pending_purge_identity(tmp_path):
    jdk = Path(os.environ.get("STS_HARNESS_JDK", r"C:\Users\a4503\.jdks\jbr-21.0.11"))
    javac = jdk / "bin" / ("javac.exe" if os.name == "nt" else "javac")
    java = jdk / "bin" / ("java.exe" if os.name == "nt" else "java")
    if not javac.is_file() or not java.is_file():
        javac = shutil.which("javac")
        java = shutil.which("java")
        if not javac or not java:
            pytest.skip("JDK required for the offline Java bridge regression")
    sources = [
        ROOT / "vendor/CommunicationMod/src/main/java/communicationmod/GridSelectionState.java",
        ROOT / "tests/java/communicationmod/GridSelectionStateTest.java",
    ]
    subprocess.run([str(javac), "--release", "8", "-d", str(tmp_path), *map(str, sources)],
                   check=True, capture_output=True, text=True, timeout=30)
    result = subprocess.run([str(java), "-cp", str(tmp_path), "communicationmod.GridSelectionStateTest"],
                            check=True, capture_output=True, text=True, timeout=30)
    assert result.stdout.strip() == "GRID_SELECTION_TESTS=PASS CHECKS=13"
