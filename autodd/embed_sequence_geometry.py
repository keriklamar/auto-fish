"""Embed the cuts from a matching Premiere XML sequence into a transcript copy."""
import argparse
from bisect import bisect_right
from fractions import Fraction
import json
from pathlib import Path

from autodd import digest, read_geometry, read_transcript
from verify_premiere_ripple import read_sequence


def check_program_coverage(fps, frames, tracks, spoken):
    active_end = max((clip.end for flags, clips in tracks.values() if flags[0] == "TRUE"
                      for clip in clips if clip.enabled), default=frames)
    last_speech = spoken[-1].end
    active_ms = round(active_end * 1000 / fps)

    def clock(ms):
        minutes, seconds = divmod(ms // 1000, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02}:{seconds:02}"

    if active_ms - last_speech >= 120_000 and last_speech * 5 < active_ms * 4:
        raise ValueError(f"Последняя реплика в JSON на {clock(last_speech)}. "
                         f"Активные клипы заканчиваются на {clock(active_ms)}. "
                         "Проверь, что экспортировал полный текст активной секвенции.")


def build_geometry(source, words, track_name, *, check_coverage=False):
    fps, ticks, frames, tracks = read_sequence(source)

    def ms(frame):
        return round(Fraction(frame * 1000, 1) / fps)

    if words[-1].end > ms(frames):
        raise ValueError("Transcript extends beyond the source sequence. Check that the files match.")

    spoken = [w for w in words if w.text]
    if not spoken:
        raise ValueError("Transcript has no recognized speech to align.")
    if check_coverage:
        check_program_coverage(fps, frames, tracks, spoken)

    def measure_track(name):
        flags, track = tracks[name]
        clips = [clip for clip in track if clip.enabled and clip.end > clip.start]
        if flags[0] != "TRUE" or not clips:
            raise ValueError(f"{name} must be an enabled track with active clips.")
        if any(left.end > right.start for left, right in zip(clips, clips[1:])):
            raise ValueError(f"{name} has overlapping frame ranges.")
        if any(abs((clip.end - clip.start) - (clip.take_out - clip.take_in)) > 1 for clip in clips):
            raise ValueError(f"{name} has a clip without a reliable frame mapping.")
        starts = [ms(c.start) for c in clips]
        ends = [ms(c.end) for c in clips]
        outside = 0
        for word in spoken:
            middle = (word.start + word.end) // 2
            index = bisect_right(starts, middle) - 1
            outside += index < 0 or middle >= ends[index]
        return outside, clips

    if track_name == "auto":
        candidates = []
        for name in tracks:
            if name.startswith("A"):
                try:
                    outside, clips = measure_track(name)
                except ValueError:
                    continue
                candidates.append((outside, int(name[1:]), name, clips))
        if not candidates or min(row[0] for row in candidates) == len(spoken):
            raise ValueError("Не нашёл активную аудиодорожку, совпадающую по времени с репликами JSON.")
        outside, _, track_name, clips = min(candidates, key=lambda row: row[:2])
    else:
        if track_name not in tracks:
            raise ValueError(f"{track_name} is absent from the source sequence.")
        outside, clips = measure_track(track_name)

    boundaries = set()
    for left, right in zip(clips, clips[1:]):
        if left.end != right.start:
            boundaries.update((left.end, right.start))
            continue
        if (left.source, left.channel) != (right.source, right.channel):
            boundaries.add(right.start)
            continue
        if left.ticks_out is not None and right.ticks_in is not None:
            continuous = abs(left.ticks_out - right.ticks_in) < ticks // 2
        else:
            continuous = left.take_out == right.take_in
        if not continuous:
            boundaries.add(right.start)

    return {"schema": 1, "cuts_ms": sorted({ms(frame) for frame in boundaries}),
            "duration_ms": ms(frames), "source_xml_sha256": digest(source),
            "reference_track": track_name}, outside, len(spoken)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("sequence_xml", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--track", default="A1")
    args = parser.parse_args()
    payload, words = read_transcript(args.transcript)
    if "autodd_geometry" in payload:
        parser.error("The transcript already includes geometry.")
    geometry, outside, total = build_geometry(args.sequence_xml, words, args.track)
    payload["autodd_geometry"] = geometry
    read_geometry(None, "", words, payload)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps({"cut_positions": len(geometry["cuts_ms"]), "track": args.track,
                      "word_midpoints_outside_track": outside, "spoken_words": total,
                      "sequence_duration_ms": geometry["duration_ms"],
                      "last_word_end_ms": words[-1].end}))


if __name__ == "__main__":
    main()
