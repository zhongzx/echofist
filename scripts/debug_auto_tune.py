import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    venv_python = root / ".venv" / "bin" / "python"
    venv_python3 = root / ".venv" / "bin" / "python3"
    target = venv_python3 if venv_python3.exists() else venv_python
    if target.exists() and Path(sys.executable).resolve() != target.resolve():
        os.execv(str(target), [str(target), *sys.argv])

    server = os.environ.get("ECHOFIST_SERVER", "85.147.201.225:8073")
    freq = os.environ.get("ECHOFIST_FREQ", "7.023")
    mode = os.environ.get("ECHOFIST_MODE", "cw")
    bandwidth = os.environ.get("ECHOFIST_BANDWIDTH", "500")
    audio_gain = os.environ.get("ECHOFIST_AUDIO_GAIN", "0.4")

    manual_tune = os.environ.get("ECHOFIST_MANUAL_TUNE", "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    enable_auto_tune = os.environ.get(
        "ECHOFIST_ENABLE_AUTO_TUNE", ""
    ).strip().lower() in {"1", "true", "yes", "on"}
    auto_tune_range = os.environ.get("ECHOFIST_AUTO_TUNE_RANGE", "7.020-7.026")
    coarse_step_hz = os.environ.get("ECHOFIST_TUNE_COARSE_STEP_HZ", "150")
    coarse_dwell = os.environ.get("ECHOFIST_TUNE_COARSE_DWELL", "1.0")
    fine_step_hz = os.environ.get("ECHOFIST_TUNE_FINE_STEP_HZ", "50")
    fine_span_hz = os.environ.get("ECHOFIST_TUNE_FINE_SPAN_HZ", "800")
    fine_dwell = os.environ.get("ECHOFIST_TUNE_FINE_DWELL", "0.9")
    min_conf = os.environ.get("ECHOFIST_TUNE_MIN_CONFIDENCE", "0.72")
    min_hit_chars = os.environ.get("ECHOFIST_TUNE_MIN_HIT_CHARS", "2")

    env = dict(os.environ)
    env.setdefault("ECHOFIST_LANG", "zh")
    env.setdefault("PYTHONUNBUFFERED", "1")

    args = [
        sys.executable,
        "-m",
        "echofist",
        "monitor",
        "-s",
        server,
        "--no-wizard",
        "--no-with-registry",
        "--no-learn",
        "--mode",
        str(mode),
        "-f",
        str(freq),
        "-b",
        str(bandwidth),
        "--play-audio",
        "--audio-gain",
        str(audio_gain),
    ]
    if manual_tune:
        args.append("--manual-tune")
    if enable_auto_tune:
        args.extend(
            [
                "--auto-tune",
                "--auto-tune-range",
                str(auto_tune_range),
                "--tune-coarse-step-hz",
                str(coarse_step_hz),
                "--tune-coarse-dwell",
                str(coarse_dwell),
                "--tune-fine-step-hz",
                str(fine_step_hz),
                "--tune-fine-span-hz",
                str(fine_span_hz),
                "--tune-fine-dwell",
                str(fine_dwell),
                "--tune-min-confidence",
                str(min_conf),
                "--tune-min-hit-chars",
                str(min_hit_chars),
            ]
        )

    print(" ".join(args))
    return int(subprocess.call(args, env=env))


if __name__ == "__main__":
    raise SystemExit(main())
