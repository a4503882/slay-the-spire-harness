from __future__ import annotations

import json
from pathlib import Path

from .canonical import atomic_write_json
from .interactive_control import InteractiveControl
from .model_backend import DEFAULT_MODEL


def display_reply(row: dict) -> str:
    """Text only: never evaluate provider text, markup, links or commands."""
    try:
        value = json.loads(row.get("text", ""))
        if isinstance(value, dict) and isinstance(value.get("reply"), str):
            return value["reply"]
    except (ValueError, TypeError):
        pass
    return row.get("text", "")[:4096]


def state_text(observation: dict) -> str:
    run = observation.get("run", {})
    combat = observation.get("combat") or {}
    player = combat.get("player", {})
    lines = [f"幕 {run.get('act', '—')}  ·  层 {run.get('floor', '—')}",
             f"生命 {run.get('current_hp', '—')} / {run.get('max_hp', '—')}  ·  金币 {run.get('gold', '—')}",
             f"当前界面：{observation.get('decision_kind', '—')}"]
    if combat:
        lines += [f"回合 {combat.get('turn', '—')}  ·  能量 {player.get('energy', '—')}  ·  格挡 {player.get('block', '—')}", "", "敌人"]
        for monster in combat.get("monsters", []):
            lines.append(f"• {monster.get('name') or monster.get('monster_id')}  HP {monster.get('current_hp', '—')}  {monster.get('intent', '')}")
        lines += ["", "手牌"]
        for card in combat.get("hand", []):
            lines.append(f"• {card.get('name') or card.get('card_id')}  费用 {card.get('cost_for_turn', card.get('cost', '—'))}")
    lines += ["", f"牌组 {len(run.get('deck', []))} 张  ·  遗物 {len(run.get('relics', []))} 个"]
    return "\n".join(lines)


def run_gui_episode(project: Path, seed: str, limits: tuple[int, int, int], control: InteractiveControl,
                    *, character_id: str = "IRONCLAD", ascension: int = 0) -> None:
    from .episode_launcher import launch_episode
    from .h2_verify import verify_h2_run
    try:
        control.emit("phase", text="正在检查环境并启动独立游戏；启动后保持暂停")
        report = launch_episode(project_root=project, mode="model_full", seed=seed,
                                max_model_calls=limits[0], max_decisions=limits[1], timeout_seconds=limits[2],
                                model=DEFAULT_MODEL, interactive_control=control, build_bridge=False,
                                character_id=character_id, ascension=ascension)
        verification = None
        if report["status"] == "passed":
            control.emit("phase", text="整局已结束，正在独立验证")
            verification = verify_h2_run(Path(report["run_root"]))
            atomic_write_json(Path(report["run_root"]) / "h2-independent-verification.json", verification)
        control.emit("finished", report=report, verification=verification)
    except Exception as exc:
        control.emit("error", text=f"{type(exc).__name__}: {exc}")
    finally:
        control.emit("worker_done")

