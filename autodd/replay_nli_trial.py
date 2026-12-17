"""Local directional entailment for edited dialogue."""

from autodd import message


def infer(model, pairs):
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    torch.set_num_threads(4)
    tokenizer=AutoTokenizer.from_pretrained(model,local_files_only=True,trust_remote_code=False)
    encoder=AutoModelForSequenceClassification.from_pretrained(
        model,local_files_only=True,trust_remote_code=False,use_safetensors=True).eval()
    label=encoder.config.label2id["entailment"]
    with torch.inference_mode():
        for i in range(0,len(pairs),32):
            premise,hypothesis=zip(*pairs[i:i+32])
            batch=tokenizer(list(premise),list(hypothesis),padding=True,truncation=True,
                            max_length=192,return_tensors="pt")
            yield from encoder(**batch).logits.softmax(dim=1)[:,label].tolist()


def recover_entailments(words, units, pack, model):
    """Offer additional later evidence after a conservative local entailment check."""
    from bisect import bisect_right
    from collections import defaultdict
    from difflib import SequenceMatcher

    from autodd import signature
    from replay_detail_trial import conflicting_substitution, details_without_support
    from scene_review import CUES

    by_case=defaultdict(list)
    for row in units:
        by_case[row["case"]].append(row)
    requests=[]
    for case in pack["cases"]:
        rows=by_case[case["case"]]
        starts=[row["first"] for row in rows]
        choices=defaultdict(dict)
        for hit in case["candidates"]:
            if hit["score"]<.60:
                continue
            x,y=hit["early_range"]
            a,b=hit["late_range"]
            first=max(0,bisect_right(starts,x)-1)
            for row in rows[first:bisect_right(starts,y-1)]:
                lo,hi=row["first"],row["stop"]
                if row["prob"]<.50 or hi>hit["late"] or any(t["issues"]<=1 for t in row["support"]):
                    continue
                l=max(a,hi)
                if l>=b:
                    continue
                left=signature(words,lo,hi)
                # Compare against complete nearby units rather than a whole question/answer window.
                for j in range(max(0,bisect_right(starts,hit["late"])-2),bisect_right(starts,hit["late"])+2):
                    if j>=len(rows):
                        break
                    later=rows[j]
                    c,d=later["first"],later["stop"]
                    if c<hi or not (l<=c<b) or words[lo].speaker!=words[c].speaker:
                        continue
                    delta=words[c].start-words[hi-1].end
                    if delta>30000 and (delta>70000 or not CUES.search(message(words,hi,c))):
                        continue
                    if words[hi-1].data["text"].rstrip().endswith("?") and not CUES.search(message(words,hi,c)):
                        continue
                    right=signature(words,c,d)
                    if len(left)<5 or len(right)<5 or len(right)>2*len(left)+6:
                        continue
                    aligned=sum(m.size for m in SequenceMatcher(None,left,right,autojunk=False).get_matching_blocks())
                    if aligned<max(4,.6*len(left)):
                        continue
                    if (details_without_support(words,lo,hi,c,d)
                        or conflicting_substitution(words,lo,hi,c,d)):
                        continue
                    confidence=hit["score"]*aligned/len(left)
                    key=c,d
                    choices[lo][key]=max(confidence,choices[lo].get(key,0))
        for row in rows:
            a,b=row["first"],row["stop"]
            for (c,d),weight in sorted(choices[a].items(),key=lambda x:x[1],reverse=True)[:3]:
                requests.append((row,c,d,weight,message(words,c,d),message(words,a,b)))
    pairs=[(p,h) for _,_,_,_,p,h in requests]
    for (row,c,d,weight,_,_),score in zip(requests,infer(model,pairs)):
        if score>=.85:
            row["support"].append(dict(later=c,later_stop=d,score=weight,issues=1,nli=score))
    for row in units:
        row["support"].sort(key=lambda take:(take["later"],take["score"]),reverse=True)
    return len(requests),sum("nli" in take for row in units for take in row["support"])
