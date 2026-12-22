"""Verify a frame-accurate ripple plan against before/after Premiere XML exports."""
import argparse
from bisect import bisect_right
from dataclasses import dataclass, replace
from fractions import Fraction
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from autodd import digest
from evaluate import duration, intervals, minus

TICKS_PER_SECOND = 254016000000


@dataclass(frozen=True)
class Clip:
    source: str
    channel: str
    enabled: bool
    start: int
    end: int
    take_in: int
    take_out: int
    ticks_in: int | None
    ticks_out: int | None


def read_sequence(path):
    root = ET.parse(path).getroot()
    sequence = root.find("sequence")
    if sequence is None:
        raise ValueError(f"{path.name}: expected a top-level sequence.")
    timebase = int(sequence.findtext("rate/timebase"))
    fps = (Fraction(timebase * 1000, 1001)
           if sequence.findtext("rate/ntsc") == "TRUE" else Fraction(timebase))
    ticks = Fraction(TICKS_PER_SECOND, 1) / fps
    if ticks.denominator != 1:
        raise ValueError(f"{path.name}: no exact Premiere tick count for this frame rate.")

    urls = {}
    for media in root.iter("file"):
        url = media.findtext("pathurl")
        key = media.get("id")
        if url and key:
            if key in urls and urls[key] != url:
                raise ValueError(f"{path.name}: file ID {key} has conflicting media URLs.")
            urls[key] = url
    tracks = {}
    for kind in ("video", "audio"):
        for no, track in enumerate(sequence.findall(f"media/{kind}/track"), 1):
            label = f"{kind[0].upper()}{no}"
            if track.find("transitionitem") is not None:
                raise ValueError(f"{path.name}, {label}: transition requires direct timeline review.")
            clips = []
            for item in track.findall("clipitem"):
                source = item.find("file")
                url = urls.get(source.get("id")) if source is not None else None
                if not url:
                    nested = item.find("sequence")
                    if nested is not None:
                        sequence_id = nested.get("id")
                        if not sequence_id:
                            raise ValueError(
                                f"{path.name}, {label}: nested sequence has no stable ID "
                                f"for {item.get('id')}."
                            )
                        url = "nested-sequence:" + sequence_id
                if not url:
                    raise ValueError(f"{path.name}, {label}: source URL missing for {item.get('id')}.")
                a, b, i, j = (int(item.findtext(k)) for k in ("start", "end", "in", "out"))
                if min(a, i) < 0 or b < a or j < i:
                    raise ValueError(f"{path.name}, {label}: unsupported clip mapping {item.get('id')}.")
                tick_in, tick_out = (item.findtext(key) for key in ("pproTicksIn", "pproTicksOut"))
                clips.append(Clip(url, item.findtext("sourcetrack/trackindex", ""),
                                  item.findtext("enabled", "TRUE") == "TRUE", a, b, i, j,
                                  int(tick_in) if tick_in is not None else None,
                                  int(tick_out) if tick_out is not None else None))
            flags = (track.findtext("enabled", "TRUE"), track.findtext("locked", "FALSE"))
            tracks[label] = flags, sorted(clips, key=lambda clip: (clip.start, clip.end))
    return fps, int(ticks), int(sequence.findtext("duration")), tracks


def projected(clips, cuts, ticks_per_frame):
    ends = [b for _, b in cuts]
    offsets = [0]
    for a, b in cuts:
        offsets.append(offsets[-1] + b - a)
    result = []
    for c in clips:
        if c.start == c.end:
            if any(a <= c.start <= b for a, b in cuts):
                raise ValueError("A cut touches a subframe clip with collapsed XML frame positions.")
            shift = offsets[bisect_right(ends, c.start)]
            result.append(replace(c, start=c.start-shift, end=c.end-shift))
            continue
        spans = minus([(c.start, c.end)], cuts)
        for a, b in spans:
            shift = offsets[bisect_right(ends, a)]
            trim_in, trim_out = a - c.start, c.end - b
            if (trim_in or trim_out) and c.end - c.start != c.take_out - c.take_in:
                raise ValueError("A cut crosses a subframe or retimed clip. Inspect exact timeline ticks.")
            if (trim_in or trim_out) and c.ticks_in is not None and c.ticks_out is not None:
                if c.ticks_out - c.ticks_in != (c.end - c.start) * ticks_per_frame:
                    raise ValueError("A cut crosses a clip with subframe timing. Inspect exact timeline ticks.")
            result.append(replace(c, start=a-shift, end=b-shift, take_in=c.take_in+trim_in,
                                  take_out=c.take_out-trim_out,
                                  ticks_in=None if c.ticks_in is None else c.ticks_in+trim_in*ticks_per_frame,
                                  ticks_out=None if c.ticks_out is None else c.ticks_out-trim_out*ticks_per_frame))
    return sorted(result, key=lambda clip: (clip.start, clip.end))


def compare(before, after, cut_frames):
    fps, ticks, before_duration, before_tracks = before
    new_fps, _, after_duration, after_tracks = after
    cuts = intervals(cut_frames)
    if fps != new_fps:
        raise ValueError("Frame rates differ.")
    if cuts and (cuts[0][0] < 0 or cuts[-1][1] > before_duration):
        raise ValueError("A cut is outside the source sequence.")
    expected_duration = before_duration - duration(cuts)
    differences = []
    if expected_duration != after_duration:
        differences.append({"field": "sequence_duration", "expected": expected_duration, "actual": after_duration})
    for track in sorted(set(before_tracks) | set(after_tracks)):
        expected = before_tracks.get(track)
        actual = after_tracks.get(track)
        if expected is None or actual is None or expected[0] != actual[0]:
            differences.append({"track": track, "field": "track_presence_or_flags"})
            continue
        model = projected(expected[1], cuts, ticks)
        clips = actual[1]
        if len(model) != len(clips):
            differences.append({"track": track, "field": "clip_count", "expected": len(model), "actual": len(clips)})
        elif model != clips:
            index = next(i for i, pair in enumerate(zip(model, clips)) if pair[0] != pair[1])
            differences.append({"track": track, "clip_index": index,
                                "expected": vars(model[index]), "actual": vars(clips[index])})
    return {"ripple_geometry_matches": not differences, "cut_frames": duration(cuts),
            "tracks": len(before_tracks), "populated_tracks": sum(bool(v[1]) for v in before_tracks.values()),
            "expected_duration_frames": expected_duration, "differences": differences}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("frame_plan", type=Path)
    args = parser.parse_args()
    plan = json.loads(args.frame_plan.read_text(encoding="utf-8-sig"))
    if plan["source_xml_sha256"] != digest(args.before):
        parser.error("The frame plan refers to a different source XML.")
    cuts = plan["cut_frames"]
    if any(type(a) is not int or type(b) is not int or not 0 <= a < b for a, b in cuts):
        parser.error("Use positive, half-open frame ranges.")
    report = compare(read_sequence(args.before), read_sequence(args.after), cuts)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ripple_geometry_matches"] else 1)


if __name__ == "__main__":
    main()
