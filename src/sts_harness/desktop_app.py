from __future__ import annotations

import argparse
import threading
import time
from pathlib import Path

from .desktop_server import create_server
from .desktop_state import DesktopState


def main() -> int:
    import webview

    parser = argparse.ArgumentParser(description="Spire Command desktop app")
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--live-link", type=Path)
    args = parser.parse_args()
    state = DesktopState(args.project_root.resolve())
    server = create_server(state)
    server_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    server_thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/#access={server.capability}"
    webview.settings["ALLOW_DOWNLOADS"] = False
    webview.settings["ALLOW_FILE_URLS"] = False
    window = webview.create_window("Spire Command · 尖塔指挥室", url, width=1440, height=960,
                                   min_size=(1040, 720), background_color="#111411", text_select=True)
    closing = threading.Event()

    def close_requested():
        if state.active():
            state.close()
            if not closing.is_set():
                closing.set()
                def wait_for_cleanup():
                    while state.active():
                        time.sleep(0.2)
                    window.destroy()
                threading.Thread(target=wait_for_cleanup, name="sts-desktop-close", daemon=True).start()
            return False
        return None

    window.events.closing += close_requested
    watching = threading.Event()
    def watch_steam_game():
        from .live_connection import load_live_link, game_alive
        link_path = args.live_link or state.project / "artifacts/steam-live/current.json"
        while not watching.wait(.5):
            if state.closing:
                continue
            if state.live_link:
                if not game_alive(state.live_link) and not state.active():
                    current_link = state.project / "artifacts/steam-live/current.json"
                    try:
                        next_link = load_live_link(current_link, state.project)
                        if next_link["game_pid"] != state.live_link["game_pid"]:
                            state.live_link = None
                            state.attach_live(next_link)
                            continue
                    except (ValueError, OSError):
                        pass
                    window.destroy()
                    return
            elif not state.active() and link_path.is_file():
                try:
                    state.attach_live(load_live_link(link_path, state.project))
                except (ValueError, OSError):
                    pass  # An old descriptor is not a reason to start any game.
    watcher = threading.Thread(target=watch_steam_game, name="sts-steam-auto-attach", daemon=True)
    watcher.start()
    try:
        webview.start(gui="edgechromium", private_mode=True, debug=False)
    finally:
        watching.set()
        state.close()
        if state.worker:
            state.worker.join()  # Owned game cleanup, bounded by existing call timeout.
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
