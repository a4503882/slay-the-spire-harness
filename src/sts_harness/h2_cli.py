from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from .canonical import atomic_write_json, strict_json_loads
from .gameplay_scope import CHARACTER_IDS
from .model_backend import DEFAULT_MODEL, ModelFailure
from .opencode_backend import OpenCodeBackend


def smoke_session(backend, session: str, result: dict) -> None:
    """Exercise continued JSON responses, not just the first fresh-session turn."""
    result.update({"inference_performed": True, "smoke_turns": []})
    for index in range(1, 4):
        expected = {"probe": "STS_H2B_MODEL_OK", "turn": index}
        turn = backend.turn(session, {"instruction": "Return only this exact JSON object, without markdown.",
                                      "response": expected}, 180)
        result["smoke_turns"].append({"turn": index, "session_id": turn.session_id,
                                       "reply": turn.text, "usage": turn.usage, "wall_ms": turn.wall_ms})
        try:
            actual = strict_json_loads(turn.text)
        except ValueError as exc:
            raise ModelFailure("SMOKE_REPLY_NOT_JSON") from exc
        if actual != expected or turn.session_id != session or turn.model != DEFAULT_MODEL:
            raise ModelFailure("SMOKE_REPLY_MISMATCH")


def main() -> int:
    parser = argparse.ArgumentParser(description="STS H2 OpenCode Go adapter")
    parser.add_argument("mode", choices=("preflight", "smoke", "combat", "run", "verify"))
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--seed", default="AMIYA20260904")
    parser.add_argument("--character", choices=CHARACTER_IDS, default="IRONCLAD")
    parser.add_argument("--ascension", type=int, choices=range(21), default=0)
    parser.add_argument("--max-model-calls", type=int)
    parser.add_argument("--max-decisions", type=int)
    parser.add_argument("--timeout-seconds", type=int)
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()
    defaults = (256, 2000, 7200) if args.mode == "run" else (32, 120, 1200)
    args.max_model_calls = defaults[0] if args.max_model_calls is None else args.max_model_calls
    args.max_decisions = defaults[1] if args.max_decisions is None else args.max_decisions
    args.timeout_seconds = defaults[2] if args.timeout_seconds is None else args.timeout_seconds
    root = args.project_root.resolve()
    output = root / ("artifacts/h2c-probes" if args.mode == "run" else "artifacts/h2b-probes") / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + f"-{args.mode}.json")
    result = None
    try:
        if args.mode in {"preflight", "smoke"}:
            with OpenCodeBackend() as backend:
                result = {"status": "passed", "mode": args.mode, "backend": backend.evidence,
                          "inference_performed": False}
                session = backend.new_session()
                if args.mode == "smoke":
                    smoke_session(backend, session, result)
                backend.close_session(session)
            result["model_process_stopped"] = backend.process.poll() is not None
        elif args.mode in {"combat", "run"}:
            from .episode_launcher import launch_episode
            result = launch_episode(project_root=root, mode="model_full" if args.mode == "run" else "model", seed=args.seed,
                                    timeout_seconds=args.timeout_seconds, max_decisions=args.max_decisions,
                                    model=DEFAULT_MODEL, max_model_calls=args.max_model_calls,
                                    build_bridge=not args.skip_build, character_id=args.character, ascension=args.ascension)
            if result["status"] == "passed":
                from .h2_verify import verify_h2_run
                verification = verify_h2_run(Path(result["run_root"]))
                atomic_write_json(Path(result["run_root"]) / "h2-independent-verification.json", verification)
                result["independent_valid"] = verification["valid"]
                if not verification["valid"]:
                    result["status"] = "failed"
        else:
            if args.run_dir is None:
                parser.error("verify requires --run-dir")
            from .h2_verify import verify_h2_run
            result = verify_h2_run(args.run_dir.resolve())
            output = args.run_dir.resolve() / "h2-independent-verification.json"
    except Exception as exc:
        from .episode_launcher import LauncherFailure
        result = {**(result or {}), "status": "failed", "error": str(exc) if isinstance(exc, (ModelFailure, LauncherFailure)) else type(exc).__name__}
    atomic_write_json(output, result)
    print(json.dumps({"status": result.get("status"), "valid": result.get("valid"),
                      "error": result.get("error"), "run_root": result.get("run_root"), "report": str(output)}))
    return 0 if result.get("status") == "passed" or result.get("valid") is True else 2


if __name__ == "__main__":
    raise SystemExit(main())
