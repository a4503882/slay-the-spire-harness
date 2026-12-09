"""Compatibility entry point for the redesigned WebView2 desktop UI."""
from .gui_runtime import display_reply, run_gui_episode, state_text


def main():
    from .desktop_app import main as launch
    return launch()


if __name__ == "__main__":
    raise SystemExit(main())
