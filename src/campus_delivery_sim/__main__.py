"""設定を読み込み、単独または比較シナリオの集計をJSONで出力する。"""

import argparse
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

from .analysis.metrics import summarize
from .analysis.output_paths import create_run_dir
from .config import load_scenario
from .simulation.arrivals import generate_inputs
from .simulation.engine import simulate


def main() -> None:
    parser = argparse.ArgumentParser(description="学内のついで配達をシミュレーションします")
    parser.add_argument("--config", type=Path, required=True, help="TOMLシナリオのパス")
    parser.add_argument("--mode", choices=("baseline", "with-passersby", "compare"), default="compare")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--extra-time-minutes", type=float, nargs="+", help="許容追加時間（分）")
    parser.add_argument("--animation", type=Path, nargs="?", const=True, metavar="PATH.gif",
                        help="移動をGIFに保存。パス省略時は日付・連番のフォルダ")
    args = parser.parse_args()
    if args.mode == "baseline" and args.extra_time_minutes is not None:
        parser.error("--extra-time-minutes は with-passersby と compare で使えます")
    if args.animation is not None:
        if args.mode != "with-passersby" or len(args.extra_time_minutes or []) > 1:
            parser.error("--animation は with-passersby の単独実行で使えます")
        if isinstance(args.animation, Path) and args.animation.suffix.lower() != ".gif":
            parser.error("--animation の出力先の拡張子は .gif にしてください")

    try:
        config = load_scenario(args.config)
        inputs = generate_inputs(config, args.seed)
        results = []
        if args.mode in ("baseline", "compare"):
            baseline = simulate(config, inputs, "baseline", args.seed)
            results.append({"mode": "baseline", **asdict(summarize(baseline))})
        if args.mode in ("with-passersby", "compare"):
            limits = args.extra_time_minutes
            if limits is None:
                limits = [2, 5, 10] if args.mode == "compare" else [config.extra_time_limit_minutes]
            for limit in limits:
                scenario = replace(config, extra_time_limit_minutes=limit)
                result = simulate(scenario, inputs, "with-passersby", args.seed)
                if args.animation is not None:
                    from .analysis.animation import save_passerby_animation

                    animation_path = create_run_dir() / "passersby.gif" if args.animation is True else args.animation
                    save_passerby_animation(scenario, inputs, result, animation_path)
                    print(f"保存先 {animation_path}", file=sys.stderr)
                results.append({
                    "mode": "with-passersby",
                    "extra_time_limit_minutes": limit,
                    **asdict(summarize(result)),
                })
    except (OSError, KeyError, TypeError, ValueError, ImportError) as error:
        parser.error(str(error))

    print(json.dumps({"seed": args.seed, "end_minute": config.end_minute, "results": results}, indent=2))


if __name__ == "__main__":
    main()
