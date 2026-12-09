import os
from pathlib import Path
import subprocess

import pytest


def test_native_codex_origin_and_pending_card_effects_offline(tmp_path):
    root = Path(__file__).resolve().parents[1]
    jdk = Path(os.environ.get("STS_HARNESS_JDK", r"C:\Users\a4503\.jdks\jbr-21.0.11"))
    javac, java = jdk / "bin/javac.exe", jdk / "bin/java.exe"
    if not javac.is_file() or not java.is_file():
        pytest.skip("JDK required for the offline Codex bridge regression")
    bridge = root / "vendor/CommunicationMod/src/main/java/communicationmod"
    converter = (bridge / "GameStateConverter.java").read_text(encoding="utf-8")
    start = converter.index("    private static HashMap<String, Object> getCardRewardState()")
    reward_method = converter[start:converter.index("    /**", start)]
    listener = (bridge / "GameStateListener.java").read_text(encoding="utf-8")
    start = listener.index("    private static boolean hasPendingDrawPileObtainEffect()")
    pending_methods = listener[start:listener.index("    /**", start)]
    assert "if (inCombat && !newScreenUp && hasPendingDrawPileObtainEffect())" in listener
    template = (root / "tests/java/communicationmod/CodexChoiceStateTest.java").read_text(encoding="utf-8")
    source = tmp_path / "CodexChoiceStateTest.java"
    source.write_text(template.replace("    // PRODUCTION_CARD_REWARD", reward_method)
                      .replace("    // PRODUCTION_PENDING_DRAW_EFFECT", pending_methods), encoding="utf-8")
    subprocess.run([str(javac), "--release", "8", "-d", str(tmp_path), str(source)],
                   check=True, capture_output=True, text=True, timeout=30)
    result = subprocess.run([str(java), "-cp", str(tmp_path), "communicationmod.CodexChoiceStateTest"],
                            check=True, capture_output=True, text=True, timeout=30)
    assert result.stdout.strip() == "CODEX_BRIDGE_TESTS=PASS"
