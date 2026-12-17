"""Diagnostic comparison. Keep this script separate from the independent processing package."""
import argparse
import json
from difflib import SequenceMatcher
from pathlib import Path

from autodd import digest, read_transcript


def anchors(left, right):
    def key(word):
        return (word.data["text"], round(word.data["duration"]*1000),
                round(word.data["confidence"], 5))
    return [(i+k,j+k) for i,j,n in SequenceMatcher(
        None,list(map(key,left)),list(map(key,right)),autojunk=False).get_matching_blocks()
        for k in range(n)]


def intervals(spans):
    result = []
    for lo,hi in sorted(spans):
        if hi <= lo:
            continue
        if result and result[-1][1] >= lo:
            result[-1] = (result[-1][0],max(result[-1][1],hi))
        else:
            result.append((lo,hi))
    return result


def duration(spans):
    return sum(hi-lo for lo,hi in spans)


def intersect(a,b):
    pairs=[]
    i=j=0
    while i<len(a) and j<len(b):
        left,right=a[i],b[j]
        lo,hi=max(left[0],right[0]),min(left[1],right[1])
        if lo<hi:
            pairs.append((lo,hi))
        if left[1] <= right[1]:
            i+=1
        else:
            j+=1
    return pairs


def minus(a,b):
    result=[]
    for lo,hi in a:
        cur=lo
        for start,end in b:
            if end<=cur:
                continue
            if start>=hi:
                break
            if start>cur:
                result.append((cur,start))
            cur=max(cur,end)
        if cur<hi:
            result.append((cur,hi))
    return result


def metric(tp, predicted, reference):
    return dict(tp=tp,predicted=predicted,reference=reference,
                precision=tp/predicted if predicted else None,
                recall=tp/reference if reference else None,
                f1=2*tp/(predicted+reference) if predicted+reference else None)


def estimate(left,right,pairs):
    cuts,ambiguous=[],[]
    for (u,v),(i,j) in zip(pairs,pairs[1:]):
        old=right[v].start-left[u].start
        new=right[j].start-left[i].start
        shrink=old-new
        if i==u+1 and j==v+1 and abs(shrink)<=10:
            continue
        lo,hi=left[u].end,left[i].start
        if shrink>10 and 0<=hi-lo-shrink<=2000:
            start=(lo+hi-shrink)//2
            cuts.append((start,start+shrink))
        elif hi>lo:
            ambiguous.append((lo,hi))
    return intervals(cuts), intervals(ambiguous)


def reviewed_measure(words, edits, gold, source_hash):
    """Score only the audited coverage when the gold is a development sample."""
    if gold["input_sha256"] != source_hash:
        raise ValueError("Gold and WITHOUT REZH differ.")

    def read_mask(key, required=True):
        spans = gold[key] if required else gold.get(key, [])
        limit = max(word.end for word in words)
        checked = []
        for lo, hi in spans:
            if type(lo) is not int or type(hi) is not int or not (0 <= lo < hi <= limit):
                raise ValueError(f"{key} must contain valid integer ranges on the WITHOUT REZH clock.")
            checked.append((lo, hi))
        return intervals(checked)

    duplicate = read_mask("duplicate_ms")
    protected = read_mask("protected_ms")
    skipped = read_mask("unmeasurable_ms", required=False)
    excluded = read_mask("unreviewed_ms", required=False)
    if intersect(duplicate, protected):
        raise ValueError("Gold cannot mark the same interval as a duplicate and protected.")
    if intersect(excluded, intervals(duplicate + protected)):
        raise ValueError("Explicitly unreviewed spans cannot have a confirmed label.")

    audited = read_mask("audited_ms") if "audited_ms" in gold else None
    reviewed = intervals(duplicate + protected)
    if audited is not None and minus(reviewed, audited):
        raise ValueError("Confirmed labels must lie inside audited_ms.")

    cuts = intervals((edit["start_ms"], edit["end_ms"]) for edit in edits)
    measurable = minus(cuts, intervals(skipped + excluded))
    counted = measurable if audited is None else intersect(measurable, audited)
    reference = minus(duplicate, skipped)
    hits = intersect(cuts, protected)
    word_losses = [
        {"word_index": i, "text": word.data["text"], "start_ms": word.start, "end_ms": word.end}
        for i, word in enumerate(words)
        if word.text and intersect([(word.start, word.end)], hits)
    ]
    outside = [] if audited is None else minus(measurable, audited)
    return {
        "reviewed_duplicate_ms": metric(duration(intersect(counted, reference)),
                                        duration(counted), duration(reference)),
        "protected_overlap_ms": duration(hits),
        "protected_overlaps": hits,
        "protected_overlap_details": [
            {"start_ms": start, "end_ms": end,
             "text": " ".join(w["text"].strip() for w in word_losses
                              if w["start_ms"] < end and start < w["end_ms"])}
            for start, end in hits
        ],
        "protected_word_count": len(word_losses),
        "protected_words": word_losses,
        "gold_unmeasurable_ms": duration(skipped),
        "predicted_unmeasurable_ms": duration(intersect(cuts, skipped)),
        "gold_unreviewed_ms": duration(excluded),
        "predicted_explicitly_unreviewed_ms": duration(intersect(cuts, excluded)),
        "predicted_outside_audit_ms": duration(outside),
        "scoped_sample": audited is not None,
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("without_rezh",type=Path)
    parser.add_argument("manual_ruba",type=Path)
    variants=parser.add_mutually_exclusive_group(required=True)
    variants.add_argument("--manifest",type=Path)
    variants.add_argument("--baseline-decisions",type=Path)
    parser.add_argument("--gold",type=Path, help="Optional reviewed duplicate intervals, on the W axis.")
    args=parser.parse_args()
    _,left=read_transcript(args.without_rezh)
    _,right=read_transcript(args.manual_ruba)
    gold_anchors=anchors(left,right)
    if not gold_anchors:
        raise ValueError("No matching transcript anchors.")
    manual_words={i for i,j in gold_anchors if left[i].text}
    first,last=gold_anchors[0][0],gold_anchors[-1][0]
    if args.manifest:
        m=json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        if m["input_sha256"]!=digest(args.without_rezh):
            raise ValueError("Result and WITHOUT REZH are from different cuts.")
        edits=m["edits"]
    else:
        edits=[]
        for line in args.baseline_decisions.read_text(encoding="utf-8-sig").splitlines():
            if line and not line.startswith("#"):
                _,a,b,_=line.split("|",3)
                a,b=int(a),int(b)
                edits.append(dict(first=a,stop=b,start_ms=left[a].start,
                                  end_ms=max(left[b-1].end,left[b].start-120)))
    auto_words={i for x in edits for i in range(x["first"],x["stop"]) if left[i].text}
    dismissed=set()
    for (u,v),(i,j) in zip(gold_anchors,gold_anchors[1:]):
        if j==v+1:
            dismissed.update(k for k in range(u+1,i) if left[k].text)
    common=auto_words & dismissed
    observed_pred=auto_words & (dismissed|manual_words)
    def spoken(indices):
        return sum(left[i].end-left[i].start for i in indices)
    estimated,excluded=estimate(left,right,gold_anchors)
    observed=minus([(left[first].start,left[last].end)],excluded)
    projected=intervals((e["start_ms"],e["end_ms"]) for e in edits)
    ref, measured=intersect(estimated,observed),intersect(projected,observed)
    out={"status":"diagnostic_only","manual_alignment_words":len(gold_anchors),
         "matched_span_ms":[left[first].start,left[last].end],
         "word_count":metric(len(common),len(observed_pred),len(dismissed)),
         "word_duration_ms":metric(spoken(common),spoken(observed_pred),spoken(dismissed)),
         "timeline_all_manual_edits_ms":metric(duration(intersect(measured,ref)),duration(measured),duration(ref)),
         "unresolved_predicted_words":len(auto_words-observed_pred),"unresolved_timeline_ms":duration(excluded)}
    if args.gold:
        gold=json.loads(args.gold.read_text(encoding="utf-8-sig"))
        out.update(status="reviewed_gold_supplied",
                   **reviewed_measure(left, edits, gold, digest(args.without_rezh)))
    print(json.dumps(out,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
