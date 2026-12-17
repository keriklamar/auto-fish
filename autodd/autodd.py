"""Generate a transcript RUBA and a review manifest from one shooting day's transcript."""
import argparse
import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from itertools import groupby
from pathlib import Path

import numpy as np
from nltk.stem.snowball import RussianStemmer
from sklearn.feature_extraction.text import TfidfVectorizer


@lru_cache(maxsize=16384)
def plain(text):
    return re.sub(r"[^а-яa-z0-9]+", " ", text.lower().replace("ё", "е")).strip()


@lru_cache(maxsize=16384)
def stem(word):
    return STEMMER.stem(word)


STEMMER = RussianStemmer()
FILLERS = frozenset(("ну", "вот", "ээ", "эм", "м", "так", "значит"))
RESTART = ("еще раз", "повторите", "повторить", "перепишем", "сбилась",
           "с начала", "с самого начала", "какой кусочек", "давайте заново", "можно сначала")
EDGE = re.compile(r"[.!?…][»\"']?\s*$")
INTRO = re.compile(r"меня зовут .{2,65}(медиатор|приветствовать|урегулировать|постара)")
FAREWELL = ("до свидания", "всего доброго", "всего вам хорошего")


@dataclass(frozen=True)
class Word:
    data: dict
    segment: int
    speaker: str
    start: int
    end: int

    @property
    def text(self):
        return plain(self.data["text"])


def read_transcript(path):
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    words = [
        Word(word, index, segment["speaker"], round(word["start"] * 1000),
             round((word["start"] + word["duration"]) * 1000))
        for index, segment in enumerate(payload["segments"]) for word in segment["words"]
    ]
    if not words or any(word.end < word.start for word in words) or any(
        left.end > right.start for left, right in zip(words, words[1:])
    ):
        raise ValueError("Expected non-overlapping, monotone Premiere word times.")
    return payload, words


def precise_word_span(word):
    """Return original Premiere word positions in milliseconds, to a microsecond."""
    start = Fraction(str(word.data["start"]))
    end = start + Fraction(str(word.data["duration"]))
    return round(start * 1000, 3), round(end * 1000, 3)


def message(words, a, b):
    return " ".join(w.data["text"].strip() for w in words[a:b] if w.text)


def new_episode_cast(words, start, opening, previous_opening):
    if words[opening].start - words[previous_opening].start < 420_000:
        return False
    past = Counter(w.speaker for w in words[max(previous_opening, start - 300):start] if w.text)
    following = Counter(w.speaker for w in words[opening:opening + 180] if w.text)
    if not past or not following:
        return False
    host = words[opening].speaker
    guests = {speaker: count for speaker, count in following.items()
              if speaker != host and count >= 14 and past[speaker] <= 0.17 * sum(past.values())}
    return sum(guests.values()) >= 0.22 * sum(following.values())


def partition(words):
    wtime = [w.start for w in words]
    openings = []
    for i, word in enumerate(words):
        if word.text != "меня":
            continue
        lead = " ".join(w.text for w in words[max(0, i - 12):i])
        tail = " ".join(w.text for w in words[i:i + 30])
        if "добрый день" in lead and INTRO.match(tail):
            openings.append(i)
    boundaries = [0]
    last_opening = None
    for point in openings:
        if last_opening is None:
            last_opening = point
            continue
        if wtime[point] - wtime[last_opening] < 180_000:
            continue
        search_begin = max(last_opening + 25, bisect_left(wtime, wtime[point] - 190_000))
        greetings = [i for i in range(max(search_begin, point - 14), point)
                     if words[i].text == "добрый" and words[i+1].text == "день"]
        if not greetings:
            continue
        boundary = greetings[-1]
        stage = " ".join(w.text for w in words[search_begin:boundary])
        opener = " ".join(w.text for w in words[point:point + 40])
        previous_opener = " ".join(w.text for w in words[last_opening:last_opening + 40])
        formal = re.search(r"инициир|встреч.{0,6}попросил|на встрече присутств", opener)
        if (formal and opener != previous_opener) or any(farewell in stage for farewell in FAREWELL) or max(
            (words[i].start - words[i-1].end for i in range(search_begin, boundary + 1)),
            default=0,
        ) > 45_000 or new_episode_cast(words, boundary, point, last_opening):
            boundaries.append(boundary)
            last_opening = point
    return boundaries + [len(words)]


def turn_starts(words, a, b):
    return [a, *(i for i in range(a + 1, b) if words[i].text and (
        words[i].segment != words[i-1].segment or words[i-1].data.get("eos") or
        EDGE.search(words[i-1].data["text"]) or words[i].start - words[i-1].end >= 420
    ))]


def signature(words, a, b):
    return tuple(stem(w.text) for w in words[a:b] if w.text and w.text not in FILLERS)


def intrasentence_start(words, i):
    return (words[i].start - words[i-1].end >= 250 or
            words[i].data["text"].lstrip()[:1].isupper())


def find_edits(words, cuts, case_edges=None):
    boundaries = case_edges or partition(words)
    anchored = cut_word_indices(words, cuts)
    features = []
    windows = (5, 9, 15)
    for count in windows:
        vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(3, 5),
                                     sublinear_tf=True, min_df=1, dtype=np.float32)
        features.append(vectorizer.fit_transform(
            " ".join(w.text for w in words[i:i + count] if w.text) for i in range(len(words))))
    removed = set()
    protected = set()
    accepted = []
    review = []
    for case, (a, b) in enumerate(zip(boundaries, boundaries[1:]), 1):
        hard = {i for i in anchored if a <= i < b}
        turns = turn_starts(words, a, b)
        starts = sorted(set(turns) | hard)
        # Allow a few leading setup words after a verified cut, without searching through the block.
        queries = sorted(set(starts) | {i+k for i in hard for k in (1, 2) if i+k < b})
        if len(queries) < 2:
            continue
        idx = np.arange(a, b)
        earlier = np.array([i in starts or (i > a and intrasentence_start(words, i)) for i in idx])
        position = {i: bisect_right(starts, i) for i in idx}
        for offset in range(len(queries), 0, -80):
            subset = queries[max(0, offset - 80):offset]
            scores = np.zeros((len(subset), b-a), np.float32)
            late = np.array(subset)
            for count, weight, vector in zip(windows, (.88, 1, .99), features):
                matrix = (vector[subset] @ vector[a:b].T).toarray()
                valid = (idx[None, :] + count <= late[:, None]) & (late[:, None] + count <= b)
                matrix[~valid] = 0
                scores = np.maximum(scores, weight * matrix)
            scores[:, ~earlier] *= .83
            for j, scores_row in reversed(list(zip(subset, scores))):
                if j in removed or j == a or not words[j].text:
                    continue
                shortlist = []
                for _ in range(10):
                    left = int(scores_row.argmax())
                    score = float(scores_row[left])
                    if score < .48:
                        break
                    i = left + a
                    scores_row[max(0, left-3):left+4] = 0
                    if i < j and i not in removed:
                        shortlist.append((i, score))
                candidates = {}
                for i, score in shortlist:
                    for begin in {i, starts[position[i] - 1]}:
                        if i - begin <= 5 and begin < j:
                            candidates[begin] = max(score, candidates.get(begin, 0))
                for i, score in sorted(candidates.items(), key=lambda item:-item[1]):
                    next_edge = starts[position[i]] if position[i] < len(starts) else b
                    if i >= next_edge or j < next_edge or next_edge - i < 4:
                        continue
                    if i > a and i not in starts and not intrasentence_start(words, i):
                        continue
                    if next_edge - i > 40 or not words[i].text:
                        continue
                    early_sig = signature(words, i, next_edge)
                    if len(early_sig) < 5 or len(set(early_sig)) < 4:
                        continue
                    later_edge = starts[position[j]] if position[j] < len(starts) else b
                    expected_end = min(later_edge, j + (next_edge - i) + 10)
                    late_end = None
                    for k in range(j+1, expected_end + 1):
                        sig = signature(words, j, k)
                        if sig == early_sig:
                            late_end = k
                            break
                        if len(sig) >= len(early_sig):
                            break
                    between = " ".join(w.text for w in words[next_edge:j])
                    cues = any(cue in between for cue in RESTART)
                    distance = words[j].start - words[next_edge-1].end
                    # A second utterance carries the exchange, for distant replays.
                    after_early = starts[position[next_edge]] if next_edge < b and position[next_edge] < len(starts) else b
                    after_late = starts[position[later_edge]] if later_edge < b and position[later_edge] < len(starts) else b
                    second_match = (next_edge < j and later_edge < b and after_early <= j and
                                    len(signature(words, next_edge, after_early)) >= 5 and
                                    signature(words, next_edge, after_early) == signature(words, later_edge, after_late))
                    same_speaker = words[i].speaker == words[j].speaker
                    early_roles = {w.speaker for w in words[i:next_edge] if w.text}
                    same_facts = late_end is not None and (
                        re.findall(r"\d+", message(words, i, next_edge))
                        == re.findall(r"\d+", message(words, j, late_end)))
                    acceptable_context = (same_speaker and len(early_roles) == 1 and
                        ((next_edge == j and distance <= 10_000) or
                         (cues and distance <= 90_000) or second_match))
                    clean_join = (next_edge == j or words[next_edge-1].data.get("eos")
                                  or EDGE.search(words[next_edge-1].data["text"]))
                    if (late_end and same_facts and acceptable_context and clean_join and
                        not any(k in removed for k in range(j, late_end)) and
                        not any(k in protected or k in removed for k in range(i, next_edge))):
                        early_range = range(i, next_edge)
                        removed.update(early_range)
                        protected.update(range(j, late_end))
                        accepted.append(dict(case=case, first=i, stop=next_edge, later=j,
                            later_stop=late_end, score=round(score, 3),
                            start_ms=words[i].start, end_ms=words[next_edge-1].end,
                            reason="sequential_content_and_restart",
                            earlier_text=message(words,i,next_edge), later_text=message(words,j,late_end)))
                    elif score >= .60:
                        review.append(dict(case=case, first=i, later=j, score=round(score, 3),
                            earlier_ms=words[i].start, later_ms=words[j].start,
                            stop=next_edge, later_stop=later_edge,
                            reason="coverage_or_restart_unconfirmed",
                            earlier_text=message(words,i,min(b,next_edge)),
                            later_text=message(words,j,min(b,j+24)),
                            earlier_context=message(words,max(a,i-12),min(b,next_edge+20)),
                            later_context=message(words,max(a,j-10),min(b,later_edge+24))))
    assert not removed & protected
    review = [entry for entry in review if entry["first"] not in removed]
    return sorted(accepted, key=lambda x:x["first"]), review, boundaries


def output_ruba(payload, words, edits, *, word_start_times=None):
    drops = {i for e in edits for i in range(e["first"], e["stop"])}
    ends, totals = [], [0]
    for e in edits:
        if ends and ends[-1] > e["start_ms"]:
            raise ValueError("Overlapping edits.")
        ends.append(e["end_ms"])
        totals.append(totals[-1] + e["end_ms"] - e["start_ms"])
    segments = []
    expected = []
    starts = word_start_times if word_start_times is not None else [word.start for word in words]
    for si, group in groupby(range(len(words)), key=lambda i: words[i].segment):
        for keep, items in groupby(group, key=lambda i:i not in drops):
            if not keep:
                list(items)
                continue
            ids = list(items)
            retained = [{**words[i].data, "start":round(
                words[i].data["start"] - float(totals[bisect_right(ends,starts[i])]/1000), 9)} for i in ids]
            begin = retained[0]["start"]
            end = retained[-1]["start"] + retained[-1]["duration"]
            segments.append({**payload["segments"][si], "start":begin,
                             "duration":round(end-begin, 9), "words":retained})
            expected.extend(ids)
    assert expected == [i for i in range(len(words)) if i not in drops]
    flat = [w for s in segments for w in s["words"]]
    if any(round((x["start"] + x["duration"])*1000) > round(y["start"]*1000)
           for x,y in zip(flat,flat[1:])):
        raise AssertionError("Output word times overlap.")
    for i, record in zip(expected, flat):
        assert {**record, "start":words[i].data["start"]} == words[i].data
    result = {**payload, "segments": segments}
    if "autodd_geometry" in payload:
        geometry = payload["autodd_geometry"]
        decode_geometry(geometry, words)
        starts = [edit["start_ms"] for edit in edits]

        def shift(time):
            return time - totals[bisect_right(ends, time)]

        def survives(time):
            prev = bisect_right(starts, time) - 1
            return prev < 0 or time >= ends[prev]

        cuts = {shift(time) for time in geometry["cuts_ms"] if survives(time)}
        cuts.update(shift(edit["end_ms"]) for edit in edits)
        result["autodd_geometry"] = {**geometry, "cuts_ms": sorted(cuts)}
        if "case_starts_ms" in geometry:
            result["autodd_geometry"]["case_starts_ms"] = sorted({
                shift(time if survives(time) else ends[bisect_right(starts, time) - 1])
                for time in geometry["case_starts_ms"]
            })
        result["autodd_geometry"]["duration_ms"] = shift(geometry.get("duration_ms", words[-1].end))
    return result


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def decode_geometry(raw, words):
    duration = raw.get("duration_ms", words[-1].end)
    if type(duration) is not int or duration < words[-1].end:
        raise ValueError("Geometry duration must include the complete transcript.")
    cuts = raw["cuts_ms"]
    if not isinstance(cuts, list) or not all(type(cut) is int and 0 <= cut <= duration for cut in cuts):
        raise ValueError("Cut map requires integer positions in milliseconds.")
    starts = raw.get("case_starts_ms")
    if starts is None:
        return cuts, None
    if (not isinstance(starts, list) or not starts or starts[0] != 0
            or not all(type(t) is int and 0 <= t < words[-1].end for t in starts)
            or sorted(set(starts)) != starts):
        raise ValueError("Case starts must be increasing from 0.")
    times = [w.start for w in words]
    boundaries = [bisect_left(times, t) for t in starts] + [len(words)]
    if sorted(set(boundaries)) != boundaries:
        raise ValueError("Case starts must map to different word positions.")
    return cuts, boundaries


def read_geometry(path, source_hash, words, payload=None):
    if payload is not None and "autodd_geometry" in payload:
        if path:
            raise ValueError("The transcript already contains explicit geometry.")
        raw = payload["autodd_geometry"]
        if not isinstance(raw, dict) or raw.get("schema") != 1:
            raise ValueError("Unknown embedded geometry schema.")
        return decode_geometry(raw, words)
    if path:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if raw.get("transcript_sha256") != source_hash:
            raise ValueError("Cut map belongs to a different transcript.")
        return decode_geometry(raw, words)
    return [], None


def cut_word_indices(words, cuts):
    times = [word.start for word in words]
    return {i for cut in cuts if (i := bisect_left(times, cut)) < len(words)}


def apply_review(path, source_hash, words, boundaries):
    from cut_checks import boundary_time, checked_gaps
    from scene_review import CUES

    plan = json.loads(path.read_text(encoding="utf-8-sig"))
    if plan.get("input_sha256") != source_hash:
        raise ValueError("Reviewed ranges belong to a different transcript.")
    if not isinstance(plan.get("edits"), list):
        raise ValueError("Expected reviewed edits.")
    protected = plan.get("protected", [])
    for span in protected:
        if (not isinstance(span,list) or len(span)!=2 or
            not all(type(value) is int for value in span) or not 0<=span[0]<span[1]<=len(words)):
            raise ValueError("Invalid protected word interval.")
    edits = []
    late_ranges = []
    for item in plan["edits"]:
        a, b = item["first"], item["stop"]
        c, d = item["later"], item["later_stop"]
        if not all(type(value) is int for value in (a, b, c, d)):
            raise ValueError("Reviewed positions must be word indices.")
        case = bisect_right(boundaries, a)
        if not 1 <= case < len(boundaries) or not boundaries[case-1] <= a < b <= c < d <= boundaries[case]:
            raise ValueError("Each reviewed cut and its later take must belong to one case.")
        rationale = item.get("reason", "").strip()
        if not rationale:
            raise ValueError("Every reviewed edit needs a reason.")
        left,right=boundary_time(words,a,b,boundaries[case-1],boundaries[case],item)
        edits.append(dict(case=case, first=a, stop=b, later=c, later_stop=d,
                          reason=rationale, start_ms=left,end_ms=right,
                          earlier_text=message(words,a,b), later_text=message(words,c,d)))
        coverage_note = item.get("coverage_note","")
        if not isinstance(coverage_note,str):
            raise ValueError("coverage_note must be text.")
        if coverage_note.strip():
            edits[-1]["coverage_note"]=coverage_note.strip()
        if "detail_evidence" in item:
            edits[-1]["detail_evidence"] = item["detail_evidence"]
        late_ranges.append((c,d))
    for item in plan.get("technical", []):
        a,b=item.get("first"),item.get("stop")
        reason=item.get("reason","").strip()
        if not (type(a) is int and type(b) is int and 0<=a<b<=len(words) and reason
                and CUES.search(plain(message(words,a,b)))):
            raise ValueError("Technical speech needs a valid range, a production cue and a reason.")
        case=bisect_right(boundaries,a)
        if b>boundaries[case]:
            raise ValueError("A technical edit cannot cross a case boundary.")
        left,right=boundary_time(words,a,b,boundaries[case-1],boundaries[case],item)
        edits.append(dict(kind="technical_speech",case=case,first=a,stop=b,
                          later=b,later_stop=b,reason=reason,start_ms=left,end_ms=right,
                          earlier_text=message(words,a,b),later_text=""))
    edits.extend(checked_gaps(plan.get("technical_gaps",[]),words,boundaries))
    edits.sort(key=lambda e:e["start_ms"])
    for current, following in zip(edits, edits[1:]):
        if current["end_ms"] > following["start_ms"]:
            raise ValueError("Reviewed ranges overlap in time.")
    for item in edits:
        if item["first"]==item["stop"]:
            continue
        if any(item["first"] < d and c < item["stop"] for c,d in late_ranges):
            raise ValueError("A reviewed edit removes a retained take.")
        if any(item["first"] < d and c < item["stop"] for c,d in protected):
            raise ValueError("A reviewed edit overlaps protected dialogue.")
    return edits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("without_rezh", type=Path)
    parser.add_argument("output_folder", type=Path)
    parser.add_argument("--cut-map", type=Path)
    parser.add_argument("--reviewed", type=Path)
    parser.add_argument("--check-coverage", action="store_true",
                        help="Require a coverage note for reviewed retakes with unmatched speech.")
    parser.add_argument("--check-details", action="store_true",
                        help="Require a retained phrase for every detail flagged in a reviewed cut.")
    parser.add_argument("--against", type=Path, help="Compare with a previous reviewed edits.json on this input.")
    parser.add_argument("--review-pack", action="store_true", help="Write case transcripts and ranked replay matches.")
    parser.add_argument("--inspect", metavar="FIRST:STOP", help="Print indexed source words without writing files.")
    args = parser.parse_args()
    if (args.check_coverage or args.check_details or args.against) and not args.reviewed:
        parser.error("Coverage, detail checks and revision comparison require --reviewed")
    source_hash = digest(args.without_rezh)
    payload, words = read_transcript(args.without_rezh)
    if args.inspect:
        import sys
        from review_pack import tc
        first,stop = map(int,args.inspect.split(":"))
        if not 0<=first<stop<=len(words):
            raise ValueError("Inspection indices are outside the transcript.")
        sys.stdout.reconfigure(encoding="utf-8")
        for idx in range(first,stop):
            word=words[idx]
            print(f"{idx:5} {tc(word.start)} - {tc(word.end)} {word.data['text']}")
        return
    cuts, edges = read_geometry(args.cut_map, source_hash, words, payload)
    if args.reviewed:
        boundaries = edges or partition(words)
        accepted = apply_review(args.reviewed, source_hash, words, boundaries)
        review = []
    else:
        accepted, review, boundaries = find_edits(words, cuts, edges)
    from review_pack import audit_ranges, write_review_pack
    checked_cuts = audit_ranges(words,accepted)
    if args.check_coverage:
        missing = [f'{item["first"]}:{item["stop"]}' for item in checked_cuts
                   if (item["unmatched_speech"] or item["semantic_flags"])
                   and item["kind"]=="retake" and not item["coverage_note"]]
        if missing:
            parser.error("Missing coverage_note for retakes: " + ", ".join(missing))
    if args.check_details:
        from cut_checks import coverage_errors
        errors = [f'{item["first"]}:{item["stop"]} {error}'
                  for item in checked_cuts if item["kind"]=="retake"
                  for error in coverage_errors(words,item,item["detail_evidence"])]
        if errors:
            import sys
            sys.stderr.reconfigure(encoding="utf-8")
            parser.error("Unresolved cut details:\n" + "\n".join(errors))
    if args.against:
        from revision_review import read_baseline, write_revision
        from review_pack import tc
        baseline = read_baseline(args.against,source_hash,boundaries)
        if args.against.resolve().parent == args.output_folder.resolve():
            parser.error("Use a separate output directory for the revised pass.")
    args.output_folder.mkdir(parents=True, exist_ok=True)
    result = output_ruba(payload, words, accepted)
    result_path = args.output_folder / "RUBA.json"
    manifest_path = args.output_folder / "edits.json"
    sources = [p for p in (args.without_rezh,args.cut_map,args.reviewed,args.against) if p]
    if {result_path.resolve(),manifest_path.resolve()} & {p.resolve() for p in sources}:
        raise ValueError("Output would overwrite an input.")
    result_path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    manifest = dict(version=8, input_sha256=source_hash, inputs=[str(args.without_rezh)],
                    geometry="supplied_cuts" if args.cut_map or "autodd_geometry" in payload else "linguistic_anchors",
                    edits=accepted, review=review, case_word_indices=boundaries)
    if args.cut_map:
        manifest["inputs"].append(str(args.cut_map))
        manifest["cut_map_sha256"] = digest(args.cut_map)
    if args.reviewed:
        manifest["inputs"].append(str(args.reviewed))
        manifest["review_sha256"] = digest(args.reviewed)
    manifest_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    audit_path = args.output_folder / "audit.json"
    if audit_path.resolve() in {p.resolve() for p in sources}:
        raise ValueError("Audit would overwrite an input.")
    audit = dict(input_sha256=source_hash, checksum_of_ruba=digest(result_path), cuts=checked_cuts)
    audit_path.write_text(json.dumps(audit,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    if args.against:
        write_revision(args.output_folder,words,boundaries,baseline,accepted,tc)
    if args.review_pack:
        case_dir = args.output_folder / ("Residual" if args.reviewed else "Cases")
        prior = accepted + review
        if args.reviewed:
            initial_edits, initial_review, _ = find_edits(words, cuts, edges)
            prior = initial_edits + initial_review
        write_review_pack(case_dir,words,boundaries,cuts,source_hash,prior,
                          reviewed=accepted if args.reviewed else None)
    print(json.dumps({"cases":len(boundaries)-1,"edits":len(accepted),"review":len(review),
                      "input_sha256":source_hash,"output_sha256":digest(result_path)}))


if __name__ == "__main__":
    main()
