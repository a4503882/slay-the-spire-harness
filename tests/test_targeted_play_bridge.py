import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_targeted_native_play_preserves_surrounded_facing_and_rejections(tmp_path):
    jdk = Path(os.environ.get("STS_HARNESS_JDK", r"C:\Users\a4503\.jdks\jbr-21.0.11"))
    javac = jdk / "bin" / ("javac.exe" if os.name == "nt" else "javac")
    java = jdk / "bin" / ("java.exe" if os.name == "nt" else "java")
    if not javac.is_file() or not java.is_file():
        javac, java = shutil.which("javac"), shutil.which("java")
        if not javac or not java:
            pytest.skip("JDK required for the offline Java bridge regression")

    bridge = ROOT / "vendor/CommunicationMod/src/main/java/communicationmod"
    source = (bridge / "CommandExecutor.java").read_text(encoding="utf-8")
    start = source.index("    private static void executePlayCommand(")
    end = source.index("    private static void executeEndCommand(", start)
    # Run the actual production method without starting the game or its UI.
    template = (ROOT / "tests/java/communicationmod/TargetedPlayCommandTest.java").read_text(encoding="utf-8")
    generated = tmp_path / "TargetedPlayCommandTest.java"
    generated.write_text(template.replace("    // PRODUCTION_PLAY_COMMAND", source[start:end]), encoding="utf-8")
    subprocess.run([str(javac), "--release", "8", "-d", str(tmp_path), str(generated),
                    str(bridge / "InvalidCommandException.java")],
                   check=True, capture_output=True, text=True, timeout=30)
    result = subprocess.run([str(java), "-cp", str(tmp_path), "communicationmod.TargetedPlayCommandTest"],
                            check=True, capture_output=True, text=True, timeout=30)
    assert result.stdout.strip() == "TARGETED_PLAY_TESTS=PASS CASES=14"
