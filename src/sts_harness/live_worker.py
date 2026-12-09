from __future__ import annotations

import os
from pathlib import Path
import secrets
import sys

from .canonical import strict_json_loads
from .h1_worker import _read_bridge_line, MAX_LINE_BYTES
from .live_runtime import LiveRuntime
from .server import H1RpcServer


def main() -> int:
    root = Path(os.environ["STS_HARNESS_RUN_DIR"]).resolve()
    identity = os.environ["STS_LIVE_ID"]
    nonce = secrets.token_hex(32)
    descriptor = root / "sidecar.json"
    def send(command):
        sys.stdout.write(command + "\n")
        sys.stdout.flush()
    runtime = LiveRuntime(run_dir=root, episode_id=f"ep_live_{identity}", native_session_id=f"native_live_{identity}",
                          environment_fingerprint_id=os.environ["STS_HARNESS_ENVIRONMENT_FINGERPRINT_ID"],
                          controller_nonce=nonce, command_sink=send, state_timeout_seconds=45)
    server = H1RpcServer(runtime, descriptor, nonce)
    try:
        server.start()
        send("ready")
        while True:
            line = _read_bridge_line(runtime)
            if not line:
                break
            if len(line) > MAX_LINE_BYTES:
                raise ValueError("live bridge document too large")
            raw = strict_json_loads(line.decode("utf-8"))
            runtime.ingest_bridge_document(raw)
        if runtime.episode_failure is not None:
            runtime.write_summary(status="failed")
            return 2
        runtime.write_summary(status="passed")
        return 0
    except Exception as exc:
        runtime.write_summary(status="failed", error=type(exc).__name__)
        return 2
    finally:
        server.close()
        descriptor.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
