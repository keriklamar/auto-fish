"""Build an AutoDD draft from an original Premiere transcript and its sequence XML."""
import argparse
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys

from autodd import read_transcript
from embed_sequence_geometry import build_geometry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("sequence", type=Path, help="Premiere xmeml from the same WITHOUT REZH sequence")
    parser.add_argument("output", type=Path)
    parser.add_argument("--track", default="A1", help="Reference audio track, or auto to select by speech coverage.")
    parser.add_argument("--check-coverage", action="store_true",
                        help="Check that the transcript reaches the end of active clips.")
    parser.add_argument("--preview", action="store_true",
                        help="Also write a Premiere XML preview and its synchronized transcript.")
    root = Path(__file__).resolve().parent
    parser.add_argument("--model", default=root / "model.json", type=Path)
    parser.add_argument("--nli", default=root / "nli", type=Path)
    parser.add_argument("--e5", type=Path, help="Directory with the optional local E5 model.")
    parser.add_argument("--e5-apply", action="store_true", help="Use E5 proposals after replay verification.")
    parser.add_argument("--e5-auto-apply", action="store_true", help="Use verified E5 proposals when E5 is available.")
    args = parser.parse_args()
    if args.output.exists() and (not args.output.is_dir() or any(args.output.iterdir())):
        parser.error("Choose an empty output folder.")
    if not args.model.is_file() or not (args.nli / "model.safetensors").is_file():
        parser.error("The local classifier or the local NLI weights are missing.")
    e5 = args.e5 or (root / "e5" if (root / "e5").is_dir() else None)
    if e5 and not find_spec("onnxruntime"):
        if args.e5 or args.e5_apply:
            parser.error("Install onnxruntime from requirements.txt to run E5.")
        print("E5 audit skipped because onnxruntime is unavailable.", flush=True)
        e5 = None
    if e5:
        from replay_e5 import MODEL, TOKENIZER

        if not (e5 / MODEL).is_file() or not (e5 / TOKENIZER).is_file():
            parser.error("The local E5 weights or tokenizer are missing.")
    elif args.e5_apply:
        parser.error("Supply --e5 or place the model in the engine's e5 directory.")
    payload, words = read_transcript(args.transcript)
    if "autodd_geometry" in payload:
        parser.error("Supply the original transcript export.")
    try:
        geom, outside, n = build_geometry(args.sequence, words, args.track, check_coverage=args.check_coverage)
    except ValueError as error:
        parser.exit(2, f"AUTODD_GEOMETRY_ERROR: {error}\n")
    payload["autodd_geometry"] = geom
    args.output.mkdir(parents=True, exist_ok=True)
    with_geometry = args.output / "input-with-geometry.json"
    with with_geometry.open("x", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(f"{len(geom['cuts_ms'])} sequence boundaries from {geom['reference_track']}. "
          f"{outside}/{n} spoken word midpoints lie outside the reference track.", flush=True)
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    command = [sys.executable, "-B", str(root / "trial_replay_runner.py"), str(with_geometry), str(args.output),
               "--model", str(args.model), "--nli", str(args.nli), "--sentence-claims", "--local-paraphrases"]
    if e5:
        command.extend(("--e5", str(e5)))
    if args.e5_apply or (args.e5_auto_apply and e5):
        command.append("--e5-apply")
    result = subprocess.run(command, env=env)
    if result.returncode or not args.preview:
        raise SystemExit(result.returncode)

    frame_plan = args.output / "FramePlan.json"
    result = subprocess.run([sys.executable, "-B", str(root / "prepare_frame_plan.py"),
                             str(args.sequence), str(with_geometry), str(args.output / "edits.json"),
                             str(frame_plan)], env=env)
    if result.returncode:
        raise SystemExit(result.returncode)
    result = subprocess.run([sys.executable, "-B", str(root / "write_ruba_xml.py"),
                             str(args.sequence), str(frame_plan), str(args.output / "RUBA-preview.xml"),
                             "--allow-partial", "--transcript", str(with_geometry),
                             "--json-output", str(args.output / "RUBA-preview.json")],
                            env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    if result.returncode:
        raise SystemExit(result.returncode)
    report = json.loads(result.stdout)
    with (args.output / "preview-verification.json").open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    status = "Complete" if report["complete"] else "Partial"
    print(f"{status} XML preview verified. See FramePlan.json for any deferred edits.", flush=True)


if __name__ == "__main__":
    main()
