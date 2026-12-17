"""Validate optional timeline edges and surface semantic differences for human review."""
from bisect import bisect_right
from difflib import SequenceMatcher
import re

COMPARISONS = {
    "больше", "более", "меньше", "менее", "лучше", "хуже", "дороже",
    "дешевле", "сильнее", "слабее", "выше", "ниже", "важнее",
}
LIMITS = {"только", "всего", "лишь", "минимум", "максимум", "кроме", "почти",
          "половину", "полностью", "целиком", "каждый", "каждое", "никогда"}
POLARITY = {"не", "нет", "нельзя", "никто", "ничего", "ни", "отказываюсь",
            "согласен", "согласна", "против", "да"}
CONDITIONS = {"если", "иначе", "вместо", "кроме", "поэтому", "пообещал",
              "пообещала", "обязуюсь", "срок", "условие", "через", "до"}
WORD_TERM = re.compile(r"[а-яёa-z0-9]+",re.I)


def boundary_time(words, start, stop, case_start, case_stop, record, pad=120):
    begin=words[start].start
    end=words[stop-1].end
    earliest=words[start-1].end if start>case_start else begin
    latest=words[stop].start if stop<case_stop else end
    default_end=max(end,latest-pad)
    left=record.get("start_ms",begin)
    right=record.get("end_ms",default_end)
    if type(left) is not int or type(right) is not int or not earliest<=left<=begin<=end<=right<=latest:
        raise ValueError(f"Edges for words {start}:{stop} must stay within the adjacent gaps.")
    if left>=right:
        raise ValueError("Edit duration must be positive.")
    return left,right


def checked_gaps(records, words, boundaries):
    out=[]
    for item in records:
        i=item.get("after")
        start,end=item.get("start_ms"),item.get("end_ms")
        reason=item.get("reason","").strip()
        if not (type(i) is int and 0<=i<len(words)-1 and i+1 not in boundaries
                and type(start) is int and type(end) is int and
                words[i].end<=start<end<=words[i+1].start and reason):
            raise ValueError("Technical gap must lie entirely between consecutive words of one case.")
        out.append(dict(kind="technical_gap",case=bisect_right(boundaries,i),
                        first=i+1,stop=i+1,later=i+1,later_stop=i+1,
                        start_ms=start,end_ms=end,reason=reason))
    return out


def tokens(word):
    return WORD_TERM.findall(word.data["text"].lower().replace("ё","е"))


def semantic_flags(words, first, stop, later, later_stop):
    """Report concrete text to check, without inferring the author's intended answer."""
    late=[part for w in words[later:later_stop] for part in tokens(w)]
    pairs=list(zip(late,late[1:]))
    late_pairs=set(pairs)
    patterns=(("comparison",COMPARISONS),("limit",LIMITS),("polarity",POLARITY),
              ("condition",CONDITIONS))
    out=[]
    content=[(i,part) for i in range(first,stop) for part in tokens(words[i])]
    for k,(i,part) in enumerate(content):
        flag=None
        if part.isdigit() and part not in late:
            flag="number"
        elif k+1<len(content) and part in COMPARISONS and content[k+1][1]=="чем" and (part,"чем") not in late_pairs:
            flag="comparison"
        else:
            for label,terms in patterns:
                if part in terms and part not in late:
                    flag=label
                    break
        if flag:
            a=max(first,i-3)
            b=min(stop,i+7)
            out.append(dict(kind=flag,word=i,start_ms=words[i].start,
                            first=a,stop=b,text=" ".join(w.data["text"].strip() for w in words[a:b])))
    return out


def unmatched_speech(words, first, stop, later, later_stop):
    """Report early phrases and content words that have no ordered lexical match."""
    from autodd import FILLERS, message, stem

    def indexed(a,b):
        return [(i,part,stem(part)) for i in range(a,b) for part in tokens(words[i])
                if part not in FILLERS]

    early = indexed(first,stop)
    late = indexed(later,later_stop)
    late_terms = {root for _,_,root in late}
    sequence = SequenceMatcher(None,[root for _,_,root in early],[root for _,_,root in late],
                               autojunk=False)
    changes = []
    for tag,a,b,c,d in sequence.get_opcodes():
        if tag == "equal" or a == b:
            continue
        edges = [a]
        for k in range(a+1,b):
            i, previous = early[k][0], early[k-1][0]
            if i != previous and (words[previous].data["text"].rstrip().endswith((".", "!", "?", "…"))
                                  or words[i].speaker != words[previous].speaker or k-edges[-1]>=22):
                edges.append(k)
        edges.append(b)
        for x,y in zip(edges,edges[1:]):
            terms = [part for _,part,root in early[x:y]
                     if (len(part) >= 4 or part.isdigit()) and root not in late_terms]
            if not terms:
                continue
            names = [i for i,part,root in early[x:y] if root not in late_terms and len(part) >= 4
                     and words[i].data["text"].lstrip()[:1].isupper()]
            left,right = early[x][0],early[y-1][0]+1
            tail = message(words,late[c][0],late[d-1][0]+1) if c < d else ""
            changes.append(dict(first=left,stop=right,start_ms=words[left].start,
                                end_ms=words[right-1].end,text=message(words,left,right),
                                context=message(words,max(first,left-4),min(stop,right+4)),
                                later_fragment=tail, terms=list(dict.fromkeys(terms)),
                                possible_name=bool(names)))
    return changes
def coverage_checks(words, entry):
    """Provide one check for each unmatched phrase and explicit factual marker."""
    from autodd import message, stem

    first, stop = entry["first"], entry["stop"]
    checks = [
        dict(id=f'phrase:{gap["first"]}:{gap["stop"]}', first=gap["first"],
             stop=gap["stop"], text=gap["text"], required=[])
        for gap in entry["unmatched_speech"]
    ]
    for flag in entry["semantic_flags"]:
        i = flag["word"]
        if flag["kind"] == "number":
            required = [part for part in tokens(words[i]) if part.isdigit()]
        else:
            required = []
        checks.append(dict(id=f'{flag["kind"]}:{i}', first=i, stop=i+1,
                           text=flag["text"], required=required))
    seen = {stem(part) for word in words[entry["later"]:entry["later_stop"]] for part in tokens(word)}
    for i in range(first + 1, stop):
        if words[i-1].text not in {"в","во","на","из","до","под","около","возле","через"}:
            continue
        raw = words[i].data["text"].lstrip()
        names = [stem(part) for part in tokens(words[i]) if len(part)>=4 and stem(part) not in seen]
        if raw[:1].isupper() and names:
            checks.append(dict(id=f"place_or_name:{i}",first=i-1,stop=i+1,
                               text=message(words,i-1,i+1),required=names))
    return list({item["id"]:item for item in checks}.values())


def coverage_errors(words, entry, evidence):
    """Validate references to the retained take. Semantic equivalence needs review."""
    from autodd import stem

    if not isinstance(evidence, dict):
        return ["detail_evidence must be an object"]
    errors = []
    cited = {}
    actual = {check["id"]:check for check in entry["detail_checks"]}
    for key in evidence.keys() - actual.keys():
        errors.append(f"{key}: stale evidence")
    for key, check in actual.items():
        item = evidence.get(key)
        if not isinstance(item, dict):
            errors.append(f'{key}: {check["text"]}')
            continue
        a,b = item.get("later"),item.get("later_stop")
        note = item.get("reason")
        if (type(a) is not int or type(b) is not int or
            not entry["later"]<=a<b<=entry["later_stop"] or b-a>35 or
            not isinstance(note,str) or not note.strip()):
            errors.append(f"{key}: cite a specific retained phrase and explain the detail")
            continue
        terms = {stem(part) for word in words[a:b] for part in tokens(word)}
        if not terms or not set(check["required"])<=terms:
            errors.append(f'{key}: the retained phrase lacks {check["text"]}')
        previous = cited.get(note.strip())
        if previous is not None and (a,b) != previous:
            errors.append(f"{key}: explain the detail using its own evidence")
        cited[note.strip()] = (a,b)
    return errors
