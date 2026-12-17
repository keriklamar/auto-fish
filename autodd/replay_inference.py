"""Extract transcript features and choose supported replays. No reference labels."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
from math import log1p
from functools import lru_cache

from autodd import FILLERS, message, signature, stem, turn_starts
from cut_checks import coverage_checks, semantic_flags, tokens, unmatched_speech
from exchange_trial import fact_conflicts
from replay_detail_trial import conflicting_substitution, details_without_support
from scene_review import CUES

def units_and_features(words, pack):
    groups=[]
    for case in pack["cases"]:
        a,b=case["first"],case["stop"]
        if a==b:
            continue
        turns=sorted(set(turn_starts(words,a,b)) | set(case.get("block_starts", ())) | {b})
        bins=defaultdict(list)
        for row in case["candidates"]:
            e,f=row["early_range"]
            g,h=row["late_range"]

            p=bisect_right(turns,e)-1
            q=bisect_right(turns,f-1)-1
            for index in range(p,q+1):
                left,right=turns[index:index+2]
                if g<=left or row["late"]<=right:
                    continue
                bins[index].append(row)
        values=[]

        for k,(i,j) in enumerate(zip(turns,turns[1:])):
            head,tail=words[i].start,words[j-1].end
            cue = bool(CUES.search(message(words,i,j)))
            exact,other=0,0
            strength=0
            same_speaker=0
            support_length=0
            support=None
            nearest=240000
            sig=signature(words,i,j)
            for row in bins[k]:
                l,h=row["late_range"]
                future=signature(words,l,h)
                hits=sum(m.size for m in SequenceMatcher(None,sig,future,autojunk=False).get_matching_blocks())
                coverage=hits/max(1,len(sig))
                if coverage>=.72:
                    other+=1
                if coverage==1 and len(sig)>=4:
                    exact+=1
                if coverage*row["score"]>strength:
                    strength=coverage*row["score"]
                    same_speaker=int(words[i].speaker==words[row["late"]].speaker)
                    support_length=len(future)
                    support=(l,h)
                nearest=min(nearest,words[row["late"]].start-head)
            prev_gap = head-words[i-1].end if i>a else 0
            next_gap = words[j].start-tail if j<b else 0
            facts=[]
            unmatched=[]
            if support is not None:
                l,h=support
                facts=fact_conflicts(message(words,i,j),message(words,l,h))
                unmatched=unmatched_speech(words,i,j,l,h)
                entry=dict(first=i,stop=j,later=l,later_stop=h,unmatched_speech=unmatched,
                           semantic_flags=semantic_flags(words,i,j,l,h))
                checks=coverage_checks(words,entry)
                facts.extend(c["id"] for c in checks if not c["id"].startswith("phrase:"))
            values.append(dict(case=case["case"],first=i,stop=j,start_ms=head,end_ms=tail,
                               guard=bool(support is not None and not facts and not unmatched),
                               local=[log1p(tail-head),len(sig),len(set(sig)),strength,exact,other,
                                      len(bins[k]),same_speaker,log1p(max(0,nearest)),support_length,
                                      cue,log1p(max(0,prev_gap)),log1p(max(0,next_gap)),
                                      int(i>a and words[i].speaker!=words[i-1].speaker),
                                      int(j<b and words[j].speaker!=words[j-1].speaker)]))
        for k,x in enumerate(values):
            prev=values[max(0,k-1)]["local"]
            nxt=values[min(len(values)-1,k+1)]["local"]
            x["features"]=x["local"] + prev[3:7]+nxt[3:7]
            groups.append(x)
    return groups


def gap_features(rows):
    result=[]
    for a,b in zip(rows,rows[1:]):
        if a["case"]!=b["case"] or a["stop"]!=b["first"]:
            continue
        lo,hi=a["end_ms"],b["start_ms"]
        if hi-lo<250:
            continue
        result.append(dict(case=a["case"],start_ms=lo,end_ms=hi,
                           features=[log1p(hi-lo)]+a["local"]+b["local"]))
    return result


def support_options(words, groups, pack):
    groups_by_case={}

    @lru_cache(maxsize=8192)
    def tape(a,b):
        return tuple((stem(word.text),i) for i in range(a,b)
                     if (word:=words[i]).text and word.text not in FILLERS)

    @lru_cache(maxsize=8192)
    def context(a,b):
        return message(words,a,b)

    for c in pack["cases"]:
        units=[x for x in groups if x["case"]==c["case"]]
        start=[u["first"] for u in units]
        start_positions=set(start)|{c["stop"]}
        options=[{} for _ in units]
        for pair in c["candidates"]:
            a,b=pair["early_range"]
            l,h=pair["late_range"]
            first=bisect_right(start,a)-1
            last=bisect_right(start,b-1)
            for k in range(first,last):
                u=units[k]
                if u["stop"]>pair["late"]:
                    continue
                left=tape(u["first"],u["stop"])
                candidate=tape(max(l,u["stop"]),h)
                blocks=SequenceMatcher(None,[term for term,_ in left],
                    [term for term,_ in candidate],autojunk=False).get_matching_blocks()[:-1]
                hits=sum(block.size for block in blocks)
                if hits<3 or hits<.64*len(left):
                    a,b=u["first"],u["stop"]
                    gap=words[max(l,b)].start-words[b-1].end
                    if 0<len(left)<=3 and 0<=gap<=12000 and pair["score"]>=.69:
                        # Keep a short answer only when every raw token is reproduced,
                        # and when adjacent context demonstrates a restart.
                        short=tuple(term for word in words[a:b] for term in tokens(word))
                        future=[(term,i) for i in range(max(l,b),h) for term in tokens(words[i])]
                        support_from=max(l,b)
                        intervening=context(b,support_from)
                        strong_neighbor=any(units[j]["local"][3]>=.62
                                            for j in (k-1,k+1) if 0<=j<len(units))
                        if len(short)>=3 and (strong_neighbor or CUES.search(intervening)):
                            for j in range(len(future)-len(short)+1):
                                chunk=future[j:j+len(short)]
                                if (tuple(t for t,_ in chunk)==short
                                        and chunk[0][1] in start_positions
                                        and chunk[-1][1]+1 in start_positions
                                        and words[a].speaker==words[chunk[0][1]].speaker
                                        and words[chunk[0][1]].start-words[b-1].end<=12000):
                                    key=(chunk[0][1],chunk[-1][1]+1)
                                    options[k][key]=max(pair["score"],options[k].get(key,0))
                    continue
                choices={(l,h)}
                # Exclude neighboring answers when the alignment tightly identifies
                # a complete replay. Keep a little room for altered wording at edges.
                if hits>=4 and hits>=.8*len(left) and pair["score"]>=.63:
                    first,last=blocks[0],blocks[-1]
                    x=candidate[first.b][1]
                    y=candidate[last.b+last.size-1][1]+1
                    x=max(u["stop"],l,x-min(5,first.a+2))
                    y=min(h,y+min(5,len(left)-last.a-last.size+2))
                    if y-x<=u["stop"]-u["first"]+12:
                        choices.add((x,y))
                for key in choices:
                    options[k][key]=max(pair["score"],options[k].get(key,0))
        # Try later starts anywhere in the case. Several distinctive adjacent
        # stems must agree before the ordered alignment and detail checks run.
        indexes=defaultdict(list)
        tokens_by_case=tape(c["first"],c["stop"])
        roots=[term for term,_ in tokens_by_case]
        positions=[i for _,i in tokens_by_case]
        for j in range(len(roots)-1):
            if len(roots[j])+len(roots[j+1])>=9:
                indexes[tuple(roots[j:j+2])].append(j)
        for u,choices in zip(units,options):
            first,stop=u["first"],u["stop"]
            if u["prob"]<.47:
                continue
            left=[term for term,_ in tape(first,stop)]
            if len(left)<6 or len(left)>55:
                continue
            votes=defaultdict(int)
            first_future=bisect_left(positions,stop)
            for k in range(len(left)-1):
                offsets=indexes.get(tuple(left[k:k+2]),())
                if len(offsets)>30:
                    continue
                for j in offsets[bisect_left(offsets,first_future):]:
                    votes[max(first_future,j-k)//5]+=1
            for bucket,count in sorted(votes.items(),key=lambda x:(x[1],x[0]),reverse=True)[:5]:
                if count<2:
                    break
                x=max(first_future,bucket*5-3)
                after=min(len(roots),x+len(left)+17)
                blocks=SequenceMatcher(None,left,roots[x:after],autojunk=False).get_matching_blocks()[:-1]
                matched=sum(m.size for m in blocks)
                if matched<.8*len(left) or blocks[0].a>2 or blocks[-1].a+blocks[-1].size<len(left)-2:
                    continue
                a,b=blocks[0],blocks[-1]
                l=positions[max(first_future,x+a.b-min(2,a.a))]
                h=positions[min(after-1,x+b.b+b.size-1+min(2,len(left)-b.a-b.size))]+1
                if l>=h or h-l>stop-first+14:
                    continue
                # A question asked again can be live dialogue. For single anchors
                # require a nearby replay, an explicit cue or a strong adjacent hit.
                gap=words[l].start-words[stop-1].end
                question=words[stop-1].data["text"].rstrip().endswith("?")
                cue=gap<=70000 and CUES.search(context(stop,l))
                same_speaker=words[first].speaker==words[l].speaker
                if not cue and (question or not same_speaker or gap>16000):
                    continue
                score=.66+.16*matched/len(left)
                choices[l,h]=max(score,choices.get((l,h),0))
        for u,choices in zip(units,options):
            first,stop=u["first"],u["stop"]
            retakes=[]
            for (l,h),score in choices.items():
                # Include only concrete retained evidence, not the general subject.
                l=max(l,stop)
                if l>=h:
                    continue
                s,t=context(first,stop),context(l,h)
                checks=coverage_checks(words,dict(first=first,stop=stop,later=l,later_stop=h,
                     semantic_flags=semantic_flags(words,first,stop,l,h),
                     unmatched_speech=unmatched_speech(words,first,stop,l,h)))
                facts=[claim for claim in fact_conflicts(s,t) if claim!="number_difference"]
                hard=any(flag["id"].startswith(("place_or_name:","comparison:"))
                         for flag in checks)
                if (not facts and not hard and not details_without_support(words,first,stop,l,h)
                        and not conflicting_substitution(words,first,stop,l,h)):
                    required=[x for x in checks if x["id"].startswith("phrase:")]
                    retakes.append(dict(later=l,later_stop=h,score=score,issues=len(required)))
            u["support"]=sorted(retakes,key=lambda x:(x["later"],x["score"]),reverse=True)
            u["technical"]=bool(CUES.fullmatch(" ".join(w.text for w in words[first:stop] if w.text)))
        groups_by_case[c["case"]]=units
    return groups_by_case


def select(units,cutoff,coverage):
    """Select right-to-left. A selected deletion cannot consume a cited later take."""
    protected=set()
    removed=set()
    decisions=[]
    for row in reversed(units):
        a,b=row["first"],row["stop"]
        if row["prob"]<cutoff or protected.intersection(range(a,b)):
            continue
        take=next((x for x in row["support"] if x["issues"]<=coverage
                   and not removed.intersection(range(x["later"],x["later_stop"]))),None)
        if take is None and not row["technical"]:
            continue
        removed.update(range(a,b))
        if take:
            protected.update(range(take["later"],take["later_stop"]))
        decisions.append(dict(first=a,stop=b,start_ms=row["start_ms"],end_ms=row["end_ms"],
                              support=take,kind="retake" if take else "technical"))
    return list(reversed(decisions))
