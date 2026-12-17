"""Check which transcript cuts can be represented as a synchronized frame plan."""
import argparse
from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher
from fractions import Fraction
import json
from math import ceil, floor
from pathlib import Path

from autodd import EDGE, digest, precise_word_span, read_transcript, signature
from audit_lapel import check_microphones
from evaluate import duration
from verify_premiere_ripple import projected, read_sequence


def frame_groups(edits, milliseconds, word_times):
    """Keep edits indivisible when their outward frame rounding overlaps."""
    groups = []
    for edit in sorted(edits, key=lambda row: row["start_ms"]):
        first, stop = edit["first"], edit["stop"]
        if not 0 <= first <= stop <= len(word_times):
            raise ValueError("Invalid transcript word range.")
        if not 0 <= edit["start_ms"] < edit["end_ms"]:
            raise ValueError("Invalid transcript time range.")
        start, end = edit["start_ms"], edit["end_ms"]
        if first < stop:
            start = min(start, word_times[first][0])
            end = max(end, word_times[stop - 1][1])
        a = floor(start / milliseconds)
        b = ceil(end / milliseconds)
        if groups and a < groups[-1][1]:
            left, right, members = groups[-1]
            groups[-1] = min(left, a), max(right, b), members + [edit]
        else:
            groups.append((a, b, [edit]))
    return groups


def dialogue_conflict(words, edit, cuts):
    a, b = edit["first"], edit["stop"]
    c, d = edit.get("later"), edit.get("later_stop")
    if c is None or d is None or not a < b <= c < d:
        return None

    early = [word for word in words[a:b] if word.text]
    late = [word for word in words[c:d] if word.text]
    match = SequenceMatcher(None, [w.text for w in early], [w.text for w in late],
                            autojunk=False).find_longest_match()
    if match.size >= 3:
        speakers = [{word.speaker for word in line[pos:pos + match.size]}
                    for line, pos in ((early, match.a), (late, match.b))]
        if all(len(ids) == 1 and all(ids) for ids in speakers) and speakers[0] != speakers[1]:
            return "The aligned phrase belongs to another transcript speaker."

    # A complete question can occur twice in a conversation with two distinct replies.
    # A gap before a reply does not turn the later question into a block opening.
    if not early or "?" not in early[-1].data["text"]:
        return None
    boundary = bisect_right(cuts, words[c].start)
    if boundary and words[c].start - cuts[boundary - 1] <= 900:
        return None
    early_end = next((i + 1 for i in range(b, c) if EDGE.search(words[i].data["text"])), c)
    late_question = next((i for i in range(c, min(d, c + 16)) if "?" in words[i].data["text"]), None)
    if late_question is None or early_end == b or not EDGE.search(words[early_end - 1].data["text"]):
        return None
    late_begin = late_question + 1
    late_end = next((i + 1 for i in range(late_begin, min(len(words), late_begin + 20))
                     if EDGE.search(words[i].data["text"])), late_begin)
    before = signature(words, b, early_end)
    after = signature(words, late_begin, late_end)
    if len(before) >= 3 and len(after) >= 3 and SequenceMatcher(None, before, after).ratio() < 0.5:
        return "The two questions have different replies, and the later question is inside a block."
    return None


def build_plan(sequence, fps, ticks, frames, tracks, words, edits, microphone_conflicts=(), cuts_ms=()):
    milliseconds = Fraction(1000, 1) / fps
    word_times = [precise_word_span(word) for word in words]
    speech = [(index, start, end) for index, (start, end) in enumerate(word_times)
              if words[index].text and start < end]
    speech_starts = [start for _, start, _ in speech]
    speech_ends = [end for _, _, end in speech]
    cuts, review, adjustments = [], [], []
    ready = 0
    for outside_a, outside_b, members in frame_groups(edits, milliseconds, word_times):
        a, b = outside_a, outside_b
        removed = {i for edit in members for i in range(edit["first"], edit["stop"])}
        begin = bisect_right(speech_ends, a * milliseconds)
        end = bisect_left(speech_starts, b * milliseconds, lo=begin)
        target = [(start, stop) for index, start, stop in speech[begin:end] if index in removed]
        neighbors = [(start, stop) for index, start, stop in speech[begin:end] if index not in removed]
        reason = next((reason for edit in members if (reason := dialogue_conflict(words, edit, cuts_ms))), None)
        if microphone_conflicts and any((e["first"], e["stop"], e.get("later"), e.get("later_stop"))
                                        in microphone_conflicts for e in members):
            reason = "The aligned words were picked up by different individual microphones."
        if reason:
            review.append({"cut_frames": [outside_a, outside_b], "reason": reason,
                           "edits_ms": [[edit["start_ms"], edit["end_ms"]] for edit in members]})
            continue
        if not 0 <= a < b <= frames:
            reason = "The rounded cut lies outside the sequence."
        elif target:
            first, last = target[0][0], target[-1][1]
            for start, stop in neighbors:
                if stop <= first:
                    a = max(a, ceil(stop / milliseconds))
                elif start >= last:
                    b = min(b, floor(start / milliseconds))
                else:
                    reason = "Retained speech falls inside the target speech range."
                    break
            if not (a * milliseconds <= first < last <= b * milliseconds):
                reason = "Full frames cannot remove the target without touching retained speech."
        elif neighbors:
            # A speech-free cut may leave a sliver of pause at its boundaries.
            raw_start = min(edit["start_ms"] for edit in members)
            raw_end = max(edit["end_ms"] for edit in members)
            for start, stop in neighbors:
                if stop <= raw_start:
                    a = max(a, ceil(stop / milliseconds))
                elif start >= raw_end:
                    b = min(b, floor(start / milliseconds))
                else:
                    reason = "The covering frame range touches retained speech."
                    break
            if a >= b:
                reason = "The covering frame range touches retained speech."
        if reason is None:
            for track, (flags, clips) in tracks.items():
                if flags[1] == "TRUE" and any(clip.start >= a or clip.end > a for clip in clips):
                    reason = f"{track}: locked track contains material affected by ripple."
                    break
                affected = [clip for clip in clips if clip.end >= a and clip.start <= b]
                try:
                    projected(affected, [(a, b)], ticks)
                except ValueError as error:
                    reason = f"{track}: {error}"
                    break
        if reason:
            review.append({"cut_frames": [outside_a, outside_b], "reason": reason,
                           "edits_ms": [[edit["start_ms"], edit["end_ms"]] for edit in members]})
        else:
            cuts.append((a, b))
            ready += len(members)
            if (a, b) != (outside_a, outside_b):
                adjustments.append({"outward_frames": [outside_a, outside_b], "applied_frames": [a, b]})
    # Check interactions between all of the accepted ranges on every track.
    for _, clips in tracks.values():
        projected(clips, cuts, ticks)
    return {"source_xml_sha256": digest(sequence), "fps": str(fps),
            "complete": not review, "cut_frames": cuts,
            "frame_ready_edits": ready, "review": review, "adjustments": adjustments}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sequence", type=Path)
    parser.add_argument("embedded_input", type=Path)
    parser.add_argument("edits", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--lapel-review", type=Path, help="Hold cuts with conflicting speaker evidence.")
    args = parser.parse_args()
    payload, words = read_transcript(args.embedded_input)
    edits = json.loads(args.edits.read_text(encoding="utf-8-sig"))
    geometry = payload.get("autodd_geometry", {})
    if geometry.get("source_xml_sha256") != digest(args.sequence):
        parser.error("The transcript was staged from a different XML.")
    if edits.get("input_sha256") != digest(args.embedded_input):
        parser.error("The edits refer to a different transcript.")
    microphone_conflicts = set()
    if args.lapel_review:
        lapel = json.loads(args.lapel_review.read_text(encoding="utf-8-sig"))
        if (lapel.get("source_xml_sha256") != digest(args.sequence)
                or lapel.get("input_sha256") != edits["input_sha256"]
                or lapel.get("edits_sha256") != digest(args.edits)):
            parser.error("The microphone report refers to a different sequence, transcript or plan.")
        microphone_conflicts = {
            (row["first"], row["stop"], row["later"], row["later_stop"])
            for row in lapel["candidates"]
            if row["planned"] and row["evidence"] == "different_tracks" and row.get("transcript_speaker_changed")
        }
    fps, ticks, frames, tracks = read_sequence(args.sequence)
    microphones, audio_warning = check_microphones(tracks, fps, words, edits["edits"])
    microphone_conflicts.update(
        (row["first"], row["stop"], row["later"], row["later_stop"])
        for row in microphones if row["early_track"] and row["late_track"]
        and row["early_track"] != row["late_track"]
    )
    report = build_plan(args.sequence, fps, ticks, frames, tracks, words, edits["edits"], microphone_conflicts,
                        geometry.get("cuts_ms", ()))
    report["microphone_checks"] = microphones
    print(audio_warning or f"Microphones checked for {len(microphones)} candidates. "
          f"Conflicts: {len(microphone_conflicts)}.")
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(f"{report['frame_ready_edits']}/{len(edits['edits'])} edits ready; "
          f"{duration(report['cut_frames'])} frames; {len(report['review'])} groups require review.")


if __name__ == "__main__":
    main()
