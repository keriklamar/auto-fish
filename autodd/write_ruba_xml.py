"""Write a new Premiere XMEML sequence from an AutoDD frame plan."""
import argparse
from bisect import bisect_right
from collections import defaultdict
from copy import deepcopy
from fractions import Fraction
from io import BytesIO
import json
from pathlib import Path
from uuid import NAMESPACE_OID, uuid5
import xml.etree.ElementTree as ET

from autodd import digest, output_ruba, precise_word_span, read_transcript
from evaluate import duration, intervals
from verify_premiere_ripple import compare, projected, read_sequence


CLIP_TIMING = {"start": "start", "end": "end", "in": "take_in", "out": "take_out",
               "pproTicksIn": "ticks_in", "pproTicksOut": "ticks_out"}


def clip_span(item):
    return int(item.findtext("start")), int(item.findtext("end"))


def rewrite_sequence(root, before, cuts, name, source_hash):
    sequence = root.find("sequence")
    _, ticks, frames, model_tracks = before
    if cuts and not 0 <= cuts[0][0] < cuts[-1][1] <= frames:
        raise ValueError("The plan needs frame ranges inside the source sequence.")
    if cuts and (sequence.findall("marker") or sequence.find("in") is not None or sequence.find("out") is not None):
        raise ValueError("Sequence markers or an in/out range need explicit timing support.")

    original = {}
    files = {}
    destinations = defaultdict(list)
    positions = {}

    for media in ("video", "audio"):
        for number, track in enumerate(sequence.findall(f"media/{media}/track"), 1):
            flags, clips = model_tracks[f"{media[0].upper()}{number}"]
            if cuts and flags[1] == "TRUE" and any(c.end > cuts[0][0] or c.start >= cuts[0][0] for c in clips):
                raise ValueError(f"{media} track {number} is locked and would move.")
            nodes = track.findall("clipitem")
            source_order = sorted(nodes, key=clip_span)
            output_nodes = {}
            for item, clip in zip(source_order, clips, strict=True):
                key = item.get("id")
                if not key or key in original:
                    raise ValueError("Each clipitem needs a unique ID.")
                original[key] = item
                file = item.find("file")
                if file is None or not file.get("id"):
                    raise ValueError(f"{key} does not have a source file ID.")
                if len(file):
                    files.setdefault(file.get("id"), file)
                pieces = projected([clip], cuts, ticks)
                if any(p.take_in != clip.take_in or p.take_out != clip.take_out for p in pieces):
                    if item.find(".//keyframe") is not None:
                        raise ValueError(f"{key} contains keyframes and needs direct timing review.")
                written = []
                for i, piece in enumerate(pieces):
                    copy = deepcopy(item)
                    if i:
                        # Assign split-piece IDs after all original IDs are known.
                        copy.attrib.pop("id")
                    for tag, field in CLIP_TIMING.items():
                        value = getattr(piece, field)
                        if value is not None:
                            copy.find(tag).text = str(value)
                    written.append(copy)
                destinations[key] = written
                output_nodes[item] = written
            # Keep non-clip elements and the track's original clip order.
            track[:] = [out for node in track for out in output_nodes.get(node, [node])]
            for index, item in enumerate(track.findall("clipitem"), 1):
                positions[item] = media, number, index

    n = 1
    for item in positions:
        if "id" in item.attrib:
            continue
        while f"clipitem-{n}" in original:
            n += 1
        item.set("id", f"clipitem-{n}")
        n += 1

    for key, source in original.items():
        for link_index, link in enumerate(source.findall("link")):
            target = link.findtext("linkclipref")
            if target not in original or clip_span(source) != clip_span(original[target]):
                raise ValueError(f"{key} has a link between clips with different timing.")
            linked = destinations[target]
            if len(linked) != len(destinations[key]):
                raise ValueError(f"{key} and its linked clip split differently.")
            for item, peer in zip(destinations[key], linked):
                if clip_span(item) != clip_span(peer):
                    raise ValueError(f"{key} and its linked clip would move out of sync.")
                output_link = item.findall("link")[link_index]
                media, number, index = positions[peer]
                for tag, value in (("linkclipref", peer.get("id")), ("mediatype", media),
                                   ("trackindex", str(number)), ("clipindex", str(index))):
                    node = output_link.find(tag)
                    if node is None:
                        node = ET.SubElement(output_link, tag)
                    node.text = value

    defined = set()
    for item in positions:
        file = item.find("file")
        key = file.get("id")
        # A definition can disappear from its original clip after a cut.
        if key not in defined:
            if key not in files:
                raise ValueError(f"Missing media definition for {key}.")
            item[list(item).index(file)] = deepcopy(files[key])
            defined.add(key)
        else:
            file[:] = []

    sequence.find("duration").text = str(frames - duration(cuts))
    sequence.find("name").text = name
    uid = sequence.find("uuid")
    if uid is not None:
        uid.text = str(uuid5(NAMESPACE_OID, source_hash + repr(cuts)))
    for attr in ("MZ.EditLine", "Monitor.ProgramZoomIn", "Monitor.ProgramZoomOut", "TL.SQVisibleBaseTime"):
        sequence.attrib.pop(attr, None)


def materialize(source, plan, name, allow_partial):
    source_hash = digest(source)
    if plan["source_xml_sha256"] != source_hash:
        raise ValueError("The plan refers to a different source XML.")
    if plan.get("complete") is not True and not allow_partial:
        raise ValueError("The plan includes unresolved edits. Use --allow-partial for a preview.")
    raw = plan["cut_frames"]
    if any(type(a) is not int or type(b) is not int or not 0 <= a < b for a, b in raw):
        raise ValueError("Use positive, half-open frame ranges.")
    cuts = intervals(raw)
    before = read_sequence(source)
    if str(before[0]) != plan.get("fps"):
        raise ValueError("Frame rate differs between the plan and source.")

    root = ET.parse(source).getroot()
    if root.tag != "xmeml" or len(root) != 1:
        raise ValueError("Expected a single top-level XMEML sequence.")
    rewrite_sequence(root, before, cuts, name, source_hash)
    header = b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n'
    rendered = header + ET.tostring(root, encoding="utf-8") + b"\n"
    exported = BytesIO(rendered)
    exported.name = source.name
    verification = compare(before, read_sequence(exported), cuts)
    if not verification["ripple_geometry_matches"]:
        raise ValueError(f"Generated XML failed geometry verification: {verification['differences']}")
    return rendered, verification


def frame_transcript(source, transcript, plan):
    payload, words = read_transcript(transcript)
    geometry = payload.pop("autodd_geometry", {})
    if geometry.get("source_xml_sha256") != digest(source):
        raise ValueError("The transcript must be staged from the same source XML as the frame plan.")
    milliseconds = 1000 / Fraction(plan["fps"])
    ranges = [(a * milliseconds, b * milliseconds) for a, b in intervals(plan["cut_frames"])]
    ends = [end for _, end in ranges]
    removed = [[] for _ in ranges]
    word_start_times = []
    for index, word in enumerate(words):
        start, end = precise_word_span(word)
        word_start_times.append(start)
        position = bisect_right(ends, start)
        if position == len(ranges):
            continue
        a, b = ranges[position]
        if end <= a:
            continue
        if not a <= start <= end <= b and word.text:
            raise ValueError(f"Frame cut {position + 1} touches a surviving transcript word.")
        removed[position].append(index)
    edits = []
    for (a, b), indices in zip(ranges, removed):
        start = indices[0] if indices else 0
        stop = indices[-1] + 1 if indices else 0
        if stop - start != len(indices):
            raise ValueError("A frame cut does not cover consecutive transcript words.")
        edits.append({"first": start, "stop": stop, "start_ms": a, "end_ms": b})
    return output_ruba(payload, words, edits, word_start_times=word_start_times)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--name", default="AutoDD RUBA")
    parser.add_argument("--allow-partial", action="store_true")
    parser.add_argument("--transcript", type=Path, help="Optional input-with-geometry.json")
    parser.add_argument("--json-output", type=Path, help="Companion transcript on the new frame timeline")
    args = parser.parse_args()
    if bool(args.transcript) != bool(args.json_output):
        parser.error("--transcript and --json-output are used together.")
    outputs = [args.output] + ([args.json_output] if args.json_output else [])
    if len({file.resolve() for file in outputs}) != len(outputs) or any(file.exists() for file in outputs):
        parser.error("Choose distinct new paths for the output files.")
    plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    rendered, report = materialize(args.source, plan, args.name, args.allow_partial)
    aligned_json = None
    if args.transcript:
        aligned = frame_transcript(args.source, args.transcript, plan)
        aligned_json = json.dumps(aligned, ensure_ascii=False, indent=2) + "\n"
    with args.output.open("xb") as output:
        output.write(rendered)
    if aligned_json is not None:
        with args.json_output.open("x", encoding="utf-8") as output:
            output.write(aligned_json)
    print(json.dumps({**report, "complete": plan.get("complete") is True}, ensure_ascii=False))


if __name__ == "__main__":
    main()
