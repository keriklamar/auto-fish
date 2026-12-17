"""Compare microphone activity over matching words without changing a cut plan."""

import argparse
from array import array
from difflib import SequenceMatcher
from functools import lru_cache
import json
from pathlib import Path
from shutil import which
import subprocess
from urllib.parse import unquote, urlsplit

from autodd import digest, read_transcript
from verify_premiere_ripple import read_sequence


def media_path(url):
    value = urlsplit(url)
    if value.scheme != "file" or value.netloc not in ("", "localhost"):
        raise ValueError("The source is not a local media file.")
    path = unquote(value.path)
    if len(path) >= 3 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return Path(path)


def matched_spans(words, row):
    early = [w for w in words[row["first"]:row["stop"]] if w.text]
    late = [w for w in words[row["later"]:row["later_stop"]] if w.text]
    match = SequenceMatcher(None, [w.text for w in early], [w.text for w in late], autojunk=False)
    a, b, count = match.find_longest_match()
    count = max((n for n in range(1, count + 1)
                 if early[a + n - 1].end - early[a].start <= 4000
                 and late[b + n - 1].end - late[b].start <= 4000), default=0)
    if count < 3:
        raise ValueError("There are fewer than three consecutive matching words within four seconds.")
    aligned = [line[i:i + count] for line, i in ((early, a), (late, b))]
    spans = [(part[0].start, part[-1].end) for part in aligned]
    speakers = [{word.speaker for word in part} for part in aligned]
    changed = all(len(ids) == 1 for ids in speakers) and speakers[0] != speakers[1]
    return spans, changed


def source_span(tracks, labels, fps, start, end):
    frames_per_ms = fps / 1000
    selections = []
    for label in labels:
        flags, clips = tracks[label]
        clip = next((c for c in clips if c.enabled and c.start <= start * frames_per_ms
                     and end * frames_per_ms <= c.end), None)
        if (flags[0] != "TRUE" or not clip or clip.end - clip.start != clip.take_out - clip.take_in
                or not clip.channel.isdigit() or int(clip.channel) < 1):
            raise ValueError(f"{label} does not have a continuous source mapping for the matched words.")
        offset = (clip.take_in - clip.start) / fps
        selections.append((media_path(clip.source), offset, int(clip.channel) - 1))
    path, offset, _ = selections[0]
    channels = [ch for _, _, ch in selections]
    if len({(p, t) for p, t, _ in selections}) != 1 or len(set(channels)) != len(labels):
        raise ValueError("The selected tracks do not share synchronized, distinct source channels.")
    return path, channels, float(offset) + start / 1000, (end - start) / 1000


@lru_cache(maxsize=32)
def audio_channels(ffprobe, path):
    options = ["-v", "error", "-select_streams", "a", "-show_entries", "stream=channels", "-of", "json"]
    out = subprocess.run([ffprobe, *options, str(path)], capture_output=True, check=True, timeout=30)
    return [(stream, channel) for stream, row in enumerate(json.loads(out.stdout)["streams"])
            for channel in range(row["channels"])]


def dominant_track(ffmpeg, ffprobe, labels, source):
    path, channels, start, seconds = source
    layout = audio_channels(ffprobe, path)
    if max(channels) >= len(layout):
        raise ValueError("The selected channel does not exist in the source media.")
    count = len(labels)
    filters = []
    for i, channel in enumerate(channels):
        stream, index = layout[channel]
        filters.append(f"[0:a:{stream}]pan=mono|c0=c{index}[mic{i}]")
    filters.append("".join(f"[mic{i}]" for i in range(count)) + f"amerge=inputs={count}[mics]")
    args = ["-nostdin", "-v", "error", "-ss", str(start), "-i", str(path), "-t", str(seconds),
            "-filter_complex", ";".join(filters), "-map", "[mics]", "-ar", "16000", "-f", "f32le", "pipe:1"]
    out = subprocess.run([ffmpeg, *args], capture_output=True, check=True, timeout=30)
    samples = array("f")
    samples.frombytes(out.stdout)
    window = 640 * count
    votes = [0] * count
    for i in range(0, len(samples) - window + 1, window):
        power = [sum(x * x for x in samples[i + channel:i + window:count]) / 640 for channel in range(count)]
        first, second = sorted(range(count), key=power.__getitem__, reverse=True)[:2]
        if power[first] >= 10 ** (-38 / 10) and power[first] >= 10 ** (8 / 10) * power[second]:
            votes[first] += 1
    most = max(range(count), key=votes.__getitem__)
    strong = votes[most] >= max(8, len(samples) // window / 5) and votes[most] * 4 >= sum(votes) * 3
    return {"dominant_track": labels[most] if strong else None, "activity_windows": dict(zip(labels, votes))}


def automatic_sources(tracks, fps, spans):
    groups = {}
    for label, (flags, clips) in tracks.items():
        if not label.startswith("A") or flags[0] != "TRUE":
            continue
        try:
            early, late = [source_span(tracks, (label,), fps, *span) for span in spans]
        except ValueError:
            continue
        if early[:2] == late[:2] and early[0].is_file():
            path, (channel,), start, length = early
            channels = groups.setdefault((path, start, late[2]), {})
            channels.setdefault(channel, label)
    if not groups:
        return None
    sources = sorted(groups, key=lambda group: len(groups[group]), reverse=True)
    first = sources[0]
    channels = groups[first]
    if len(channels) < 2 or (len(sources) > 1 and len(channels) == len(groups[sources[1]])):
        return None
    path, early_start, late_start = first
    return tuple(channels.values()), [(path, tuple(channels), start, (end - begin) / 1000)
                                      for start, (begin, end) in zip((early_start, late_start), spans)]


def decoded_dominant_track(av, labels, source):
    import numpy as np

    path, channels, start, seconds = source
    powers = {}
    with av.open(str(path)) as media:
        layout = [(stream, index) for stream in media.streams.audio
                  for index in range(stream.codec_context.channels)]
        if start < 0 or max(channels) >= len(layout):
            raise ValueError("Invalid source audio mapping.")
        for channel in channels:
            stream, index = layout[channel]
            rate = stream.rate
            size = round(seconds * rate)
            samples = np.zeros(size)
            origin = stream.start_time or 0
            media.seek(round(start / stream.time_base) + origin, stream=stream, backward=True)
            count = 0
            for frame in media.decode(stream):
                if frame.pts is None or frame.sample_rate != rate:
                    raise ValueError("Cannot align audio samples to the source timeline.")
                offset = round(((frame.pts - origin) * stream.time_base - start) * rate)
                if offset >= size:
                    break
                left, right = max(0, offset), min(size, offset + frame.samples)
                if left >= right:
                    continue
                data = frame.to_ndarray()
                values = data[index] if frame.format.is_planar else data.reshape(-1, frame.layout.nb_channels)[:, index]
                scale = 1 << (values.dtype.itemsize * 8 - 1) if values.dtype.kind == "i" else 1
                if values.dtype.kind not in "if":
                    raise ValueError("Unsupported microphone sample format.")
                samples[left:right] = values[left - offset:right - offset] / scale
                count += right - left
            if count < size * 0.9:
                raise ValueError("Incomplete audio for the matched phrase.")
            window = round(rate * 0.04)
            powers[channel] = (samples[:size // window * window].reshape(-1, window) ** 2).mean(axis=1)
    power = np.column_stack(list(powers.values()))
    first, second = np.argsort(power, axis=1)[:, -2:].T[::-1]
    rows = np.arange(len(power))
    strong = (power[rows, first] >= 10 ** (-38 / 10)) & (power[rows, first] >= 10 ** (8 / 10) * power[rows, second])
    votes = np.bincount(first[strong], minlength=len(labels))
    most = int(votes.argmax())
    return labels[most] if votes[most] >= max(8, len(power) / 5) and votes[most] * 4 >= votes.sum() * 3 else None


def check_microphones(tracks, fps, words, edits):
    try:
        import av
    except ImportError:
        return [], "PyAV is unavailable."
    rows = []
    for row in edits:
        a, b = row["first"], row["stop"]
        c, d = row.get("later"), row.get("later_stop")
        if c is None or d is None or not a < b <= c < d:
            continue
        try:
            spans, _ = matched_spans(words, row)
            routing = automatic_sources(tracks, fps, spans)
            if routing is None:
                continue
            labels, sources = routing
            early, late = [decoded_dominant_track(av, labels, source) for source in sources]
        except (ValueError, OSError, av.FFmpegError):
            continue
        rows.append({"first": a, "stop": b, "later": c, "later_stop": d,
                     "early_track": early, "late_track": late})
    return rows, ""


def audit(ffmpeg, ffprobe, tracks, labels, fps, words, row):
    result = {key: row[key] for key in ("case", "first", "stop", "later", "later_stop",
                                       "start_ms", "end_ms", "reason", "planned")}
    try:
        spans, speaker_changed = matched_spans(words, row)
        early, late = [source_span(tracks, labels, fps, *span) for span in spans]
        if early[:2] != late[:2]:
            raise ValueError("The two passages use different microphone recordings or routing.")
        before, after = [dominant_track(ffmpeg, ffprobe, labels, source) for source in (early, late)]
        result.update(matched_spans_ms=spans, transcript_speaker_changed=speaker_changed, early=before, late=after)
        a, b = before["dominant_track"], after["dominant_track"]
        result["evidence"] = ("same_track" if a == b else "different_tracks") if a and b else "uncertain"
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        result.update(evidence="unavailable", explanation=str(error))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sequence", type=Path)
    parser.add_argument("embedded_input", type=Path)
    parser.add_argument("edits", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tracks", nargs="+", required=True, help="Timeline tracks with individual microphones.")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--include-selected", action="store_true", help="Also audit chosen retakes.")
    parser.add_argument("--case", type=int, help="Audit only this case number.")
    args = parser.parse_args()
    if not which(args.ffmpeg) or not which(args.ffprobe):
        parser.error("Set --ffmpeg and --ffprobe to the installed FFmpeg tools.")
    fps, _, _, tracks = read_sequence(args.sequence)
    if len(set(args.tracks)) < 2 or len(set(args.tracks)) != len(args.tracks) or not set(args.tracks) <= tracks.keys():
        parser.error("Select at least two distinct microphone tracks present in the XML.")
    payload, words = read_transcript(args.embedded_input)
    edits = json.loads(args.edits.read_text(encoding="utf-8-sig"))
    if (payload.get("autodd_geometry", {}).get("source_xml_sha256") != digest(args.sequence)
            or edits.get("input_sha256") != digest(args.embedded_input)):
        parser.error("The XML, embedded transcript and edits must belong to the same run.")
    rows = [dict(row, planned=False) for row in edits.get("review_only_speech", [])]
    if args.include_selected:
        rows.extend(dict(row, planned=True) for row in edits["edits"]
                    if row["first"] < row["stop"] <= row["later"] < row["later_stop"])
    cases = [row for row in rows if args.case is None or row["case"] == args.case]
    result = [audit(args.ffmpeg, args.ffprobe, tracks, args.tracks, fps, words, row) for row in cases]
    with args.output.open("x", encoding="utf-8") as file:
        json.dump({"source_xml_sha256": digest(args.sequence), "input_sha256": edits["input_sha256"],
                   "edits_sha256": digest(args.edits), "microphone_tracks": args.tracks, "candidates": result},
                  file, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
