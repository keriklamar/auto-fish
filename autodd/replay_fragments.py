"""Low-risk boundaries and partial retake proposals for the private runner."""
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import groupby

from autodd import message, stem, turn_starts
from cut_checks import tokens
from scene_review import CUES

PREPOSITIONS = set("в во на из к ко от до за с со для под у при через около возле перед".split())
CONNECTORS = PREPOSITIONS | set("и или а но если чтобы что как либо".split())


def safe_join(words, first, stop, case_end):
    # A parser boundary can separate a preposition from its noun. Keep both
    # sides of a dependency unless the cut includes the complete phrase.
    if stop < case_end:
        last = words[stop-1].text
        if last in CONNECTORS:
            return False
    if first > 0 and words[first-1].text in PREPOSITIONS:
        return False
    return True


def fragment_candidates(words, rows, pack, edges):
    """Offer completed lexical fragments within otherwise mixed attempts."""
    @lru_cache(maxsize=4096)
    def tape(a,b):
        return tuple((term,i) for i in range(a,b) for term in tokens(words[i]))

    proposals=[]
    for case in pack["cases"]:
        n,a,b=case["case"],case["first"],case["stop"]
        breaks=set(turn_starts(words,a,b))|{b}
        starts=[r["first"] for r in rows if r["case"]==n]
        units={r["first"]:r for r in rows if r["case"]==n}
        for hit in case["candidates"]:
            if hit["score"]<.56:
                continue
            x,y=hit["early_range"]
            l,h=hit["late_range"]
            y=min(y,hit["late"])
            l=max(y,l)
            if x>=y or l>=h:
                continue
            before,after=tape(x,y),tape(l,h)
            if min(len(before),len(after))<5:
                continue
            match=SequenceMatcher(None,[s for s,_ in before],[s for s,_ in after],autojunk=False)
            for block in match.get_matching_blocks():
                if block.size<5:
                    continue
                left,tail=before[block.a][1],before[block.a+block.size-1][1]+1
                future,end=after[block.b][1],after[block.b+block.size-1][1]+1
                if before[block.a:block.a+block.size] != tape(left,tail):
                    continue
                if after[block.b:block.b+block.size] != tape(future,end):
                    continue
                idx=bisect_left(starts,left)
                idx=max(0,idx-(idx==len(starts) or starts[idx]!=left))
                row=units[starts[idx]]
                if tail>row["stop"] or (left==row["first"] and tail==row["stop"]):
                    continue
                at_start=left in breaks or words[left-1].data["text"].rstrip().endswith((",", ":", ";"))
                at_end=tail in breaks or words[tail-1].data["text"].rstrip().endswith((".","?","!","…"))
                if not at_start or not at_end or not safe_join(words,left,tail,b):
                    continue
                if not safe_join(words,future,end,b) or words[left].speaker!=words[future].speaker:
                    continue
                unique=len({term for term,_ in before[block.a:block.a+block.size]})
                same_role=all(words[i].speaker==words[j].speaker
                              for (_,i),(_,j) in zip(tape(left,tail),tape(future,end)))
                gap=words[future].start-words[tail-1].end
                cue=gap<=70000 and CUES.search(message(words,tail,future))
                if unique<4 or not same_role or not (cue or (gap<=9500 and row["prob"]>=.55)):
                    continue
                proposals.append(dict(first=left,stop=tail,start_ms=words[left].start,
                     end_ms=words[tail-1].end,kind="retake",
                     support=dict(later=future,later_stop=end,issues=0,score=hit["score"])))
    return proposals


def add_fragments(chosen, proposals):
    discarded={i for item in chosen for i in range(item["first"],item["stop"])}
    retained={i for item in chosen if item["support"]
              for i in range(item["support"]["later"],item["support"]["later_stop"])}
    slots=[]
    for item in sorted(proposals,key=lambda x:(x["support"]["later"],x["stop"]-x["first"]),reverse=True):
        a,b=item["first"],item["stop"]
        c,d=item["support"]["later"],item["support"]["later_stop"]
        if (discarded|retained).intersection(range(a,b)) or discarded.intersection(range(c,d)):
            continue
        discarded.update(range(a,b))
        retained.update(range(c,d))
        slots.append(item)
    return sorted(chosen+slots,key=lambda x:x["first"]),len(slots)

STRICT_RESTART = re.compile(
    r"\b(?:давайте|можно|давай) (?:тогда )?(?:еще раз|сначала|заново)\b|\bс самого начала\b"
)


def recover_exact_units(words, rows, pack, edges):
    """Offer complete literal repeats with local restart evidence."""



    rows_by_case=defaultdict(list)
    for row in rows:
        rows_by_case[row["case"]].append(row)
    result=[]
    for case in pack["cases"]:
        number,a,b=case["case"],case["first"],case["stop"]
        units=rows_by_case[number]
        start=[u["first"] for u in units]
        boundaries=set(start)|{b}
        hits=defaultdict(list)
        for link in case["candidates"]:
            x,y=link["early_range"]
            if link["score"]>=.60:
                k=max(0,bisect_right(start,x)-1)
                for unit in units[k:bisect_right(start,y-1)]:
                    if unit["stop"]<=link["late"]:
                        hits[unit["first"]].append(link)
        for u in units:
            first,stop=u["first"],u["stop"]
            if u["prob"]>=.50 or not safe_join(words,first,stop,edges[number]):
                continue
            speaker=words[first].speaker
            spoken=tuple(term for i in range(first,stop) for term in tokens(words[i]))
            if (len(spoken)<5 or len(set(spoken))<4
                or any(words[i].speaker!=speaker for i in range(first,stop) if words[i].text)):
                continue
            for hit in hits[first]:
                l,h=hit["late_range"]
                future=[(term,i) for i in range(max(stop,l),h) for term in tokens(words[i])]
                for k in range(len(future)-len(spoken)+1):
                    match=future[k:k+len(spoken)]
                    if tuple(t for t,_ in match)!=spoken:
                        continue
                    target,end=match[0][1],match[-1][1]+1
                    if target not in boundaries or end not in boundaries:
                        continue
                    if any(words[i].speaker!=speaker for _,i in match):
                        continue
                    ms=words[target].start-words[stop-1].end
                    if ms>70000:
                        continue
                    same_neighbor=(stop==target and ms<=2200
                                   and not words[stop-1].data["text"].rstrip().endswith("?"))
                    cue=STRICT_RESTART.search(message(words,stop,target))
                    if not (same_neighbor or cue):
                        continue
                    result.append(dict(first=first,stop=stop,start_ms=words[first].start,
                                       end_ms=words[stop-1].end,kind="retake",
                                       support=dict(later=target,later_stop=end,issues=0,score=hit["score"])))
    return result

def recover_linked_units(words, groups, chosen, edges):
    """Offer a missing line when adjacent cuts independently locate the same replay."""
    basis=sorted((item for item in chosen if item["support"]),key=lambda x:x["first"])
    if not basis:
        return []
    starts=[item["first"] for item in basis]
    result=[]
    for case,units in groups.items():
        for row in units:
            a,b=row["first"],row["stop"]
            if not (.30<=row["prob"]<.50 and row["local"][3]>=.44
                 and safe_join(words,a,b,edges[case])):
                continue
            k=bisect_left(starts,a)
            neighbors=[(x,x["first"]<a) for x in basis[max(0,k-2):k+2]
                       if edges[case-1]<=x["first"]<edges[case] and
                       (0<=a-x["stop"]<=16 or 0<=x["first"]-b<=16)]
            for take in row["support"]:
                c,d=take["later"],take["later_stop"]
                if take["issues"] or take["score"]<.64:
                    continue
                for other,before in neighbors:
                    prior=other["support"]
                    order=((0<=c-prior["later_stop"]<=20) if before else
                           (0<=prior["later"]-d<=20))
                    spacing=abs((words[c].start-words[a].start)-
                                (words[prior["later"]].start-words[other["first"]].start))
                    if order and spacing<=6500:
                        result.append(dict(first=a,stop=b,start_ms=row["start_ms"],
                                           end_ms=row["end_ms"],kind="retake",support=take))
                        break
    return result


def collapse_stumble(terms):
    """Collapse one immediate repetition of a word or short phrase."""
    for size in (3, 2, 1):
        for start in range(len(terms) - size * 2 + 1):
            middle = start + size
            if terms[start:middle] == terms[middle:middle + size]:
                return terms[:middle] + terms[middle + size:]
    return terms


def recover_contiguous_attempts(words, rows, edges, decisions):
    """Find consecutive takes split by transcript punctuation or a short stumble."""
    from replay_detail_trial import conflicting_substitution, details_without_support

    by_case = defaultdict(list)
    for row in rows:
        by_case[row["case"]].append(row)
    result = decisions
    count = 0

    def raw(first, stop):
        return tuple(term for word in words[first:stop] for term in tokens(word))

    for case, units in by_case.items():
        right = edges[case]
        for j in range(len(units) - 1, 1, -1):
            late = units[j]["first"]
            if words[late].start - words[late - 1].end > 2500:
                continue
            for i in range(max(0, j - 4), j - 1):
                early = units[i]["first"]
                if words[late].start - words[early].start > 15000:
                    continue
                start_terms = raw(early, late)
                end_early = late
                if len(start_terms) < 7 or len(start_terms) > 27:
                    continue
                if (start_terms[-1] == start_terms[0] and start_terms[-1] in CONNECTORS
                        and len(raw(late - 1, late)) == 1):
                    end_early -= 1
                    start_terms = raw(early, end_early)
                canonical = collapse_stumble(start_terms)
                if len(canonical) < 7 or len(set(canonical)) < 6:
                    continue
                if not safe_join(words, early, end_early, right):
                    continue
                early_speakers = {word.speaker for word in words[early:late] if word.text}
                if early_speakers != {words[late].speaker}:
                    continue
                for end in range(late + 6, min(right, late + len(canonical) + 6) + 1):
                    tail_terms = raw(late, end)
                    if len(tail_terms) > len(canonical):
                        break
                    if tail_terms != canonical or not safe_join(words, late, end, right):
                        continue
                    mark = next((w.data["text"].rstrip() for w in reversed(words[late:end]) if w.text), "")
                    if not mark.endswith((".", "!", "?", "…")):
                        continue
                    if any(w.speaker != words[late].speaker for w in words[late:end] if w.text):
                        continue
                    if end_early < late:
                        # The abandoned connector is repeated at the start of the new take.
                        cut_end = late
                    else:
                        cut_end = end_early
                    if details_without_support(words, early, cut_end, late, end) or conflicting_substitution(
                            words, early, cut_end, late, end):
                        continue
                    covered = [x for x in result if x["first"] < cut_end and early < x["stop"]]
                    if any(x["first"] < early or x["stop"] > cut_end or not x["support"]
                           or x["support"]["later"] >= end or x["support"]["later_stop"] <= late
                           for x in covered):
                        continue
                    proposal = dict(first=early, stop=cut_end, start_ms=words[early].start,
                                    end_ms=words[cut_end - 1].end, kind="retake",
                                    support=dict(later=late, later_stop=end, issues=0, score=1.0))
                    remainder = [x for x in result if x not in covered]
                    revised, accepted = add_fragments(remainder, [proposal])
                    if accepted:
                        result = revised
                        count += 1
                    break
    return result, count


def recover_literal_exchanges(words, groups, pack, edges):
    """Offer clause-level cuts supported by a repeated exchange across two speakers."""
    proposals = []
    for case in pack["cases"]:
        number = case["case"]
        units = groups[number]
        anchors = set(case.get("block_starts", ()))
        if not anchors:
            continue
        right = edges[number]

        def clause(row):
            a, b = row["first"], row["stop"]
            spoken = tuple(token for word in words[a:b] for token in tokens(word))
            role = words[a].speaker
            if (not 3 <= len(spoken) <= 35 or not safe_join(words, a, b, right)
                    or any(w.speaker != role for w in words[a:b] if w.text)):
                return None
            return role, spoken

        clauses = [clause(row) for row in units]
        exchanges = defaultdict(list)
        for i, (head, reply) in enumerate(zip(clauses, clauses[1:])):
            if not head or not reply or head[0] == reply[0]:
                continue
            if len(set(head[1] + reply[1])) < 8:
                continue
            gap = words[units[i + 1]["first"]].start - words[units[i]["stop"] - 1].end
            if gap <= 2500:
                exchanges[head, reply].append(i)
        for occurrences in exchanges.values():
            # Resolve from the latest eligible block head. No gap between attempts is removed.
            future = occurrences[-1]
            if units[future]["first"] not in anchors:
                continue
            for i in occurrences:
                if i + 1 >= future:
                    break
                for early, later in zip(units[i:i + 2], units[future:future + 2]):
                    a, b = early["first"], early["stop"]
                    proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                         end_ms=words[b - 1].end, kind="retake",
                                         support=dict(later=later["first"], later_stop=later["stop"],
                                                      issues=0, score=1.0, verified_exchange=True)))
    return proposals


def recover_interrupted_prefixes(words, groups, pack, edges):
    """Recover an abandoned clause immediately completed after a sequence cut."""
    proposals = []
    for case in pack["cases"]:
        number = case["case"]
        anchors = set(case.get("block_starts", ()))
        if not anchors:
            continue
        units = groups[number]
        for early, late in zip(units, units[1:]):
            a, b = early["first"], early["stop"]
            c, d = late["first"], late["stop"]
            if b != c or not any(i in anchors for i in range(max(a, c - 2), c + 1)):
                continue
            if words[c].start - words[b - 1].end > 2500:
                continue
            left = [token for word in words[a:b] for token in tokens(word)]
            right = [token for word in words[c:d] for token in tokens(word)]
            if (not 5 <= len(left) <= 23 or not 1 <= len(right) - len(left) <= 8
                    or right[:len(left)] != left or len(set(left)) < 5
                    or "не" in right[len(left):] or "нет" in right[len(left):]):
                continue
            speaker = words[a].speaker
            if any(word.text and word.speaker != speaker for word in words[a:d]):
                continue
            tail = next((w.data["text"].rstrip() for w in reversed(words[a:b]) if w.text), "")
            final = next((w.data["text"].rstrip() for w in reversed(words[c:d]) if w.text), "")
            if tail.endswith((".", "!", "?")) or not final.endswith((".", "!")):
                continue
            separate_opening = a in anchors and a > edges[number - 1] and words[a - 1].speaker != speaker
            if not safe_join(words, a, b, edges[number]) and not (
                    separate_opening and words[b - 1].text not in CONNECTORS):
                continue
            proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                  end_ms=words[b - 1].end, kind="retake",
                                  support=dict(later=c, later_stop=d, issues=0, score=1.0,
                                               method="interrupted_prefix")))
    return proposals


def recover_interrupted_statements(words, cases):
    """Recover a literal restart after an unfinished connective at a real cut."""
    proposals = []
    for case in cases:
        lower, upper = case["first"], case["stop"]
        turns = set(turn_starts(words, lower, upper))
        for seam in reversed(case["block_starts"]):
            if not lower < seam < upper:
                continue
            late = next((i for i in range(seam, min(upper, seam + 3)) if words[i].text), None)
            if late is None:
                continue
            end = seam
            while end > lower and not words[end - 1].text:
                end -= 1
            if (end <= lower or words[end - 1].text not in {"что", "чтобы", "если", "как"}
                    or words[late].start - words[end - 1].end > 3000):
                continue
            speaker = words[late].speaker
            if words[end - 1].speaker != speaker:
                continue
            for first in range(max(lower, end - 24), end):
                previous = words[first - 1] if first > lower else None
                if (first not in turns and (previous is None or
                        not previous.data["text"].rstrip().endswith((",", ":", ";")))):
                    continue
                if previous is not None and previous.text in PREPOSITIONS:
                    continue
                early = [word for word in words[first:end] if word.text]
                if len({word.text for word in early if len(word.text) >= 4}) < 4:
                    continue
                future = [(i, words[i]) for i in range(late, min(upper, late + len(early) + 5)) if words[i].text]
                if len(future) <= len(early):
                    continue
                continuation, following = future[len(early)]
                if (any(word.speaker != speaker for word in (*early, *(w for _, w in future[:len(early) + 1])))
                        or [tokens(word) for word in early] != [tokens(word) for _, word in future[:len(early)]]
                        or following.start - future[len(early) - 1][1].end > 1400
                        or future[len(early) - 1][1].data["text"].rstrip().endswith((".", "?", "!"))):
                    continue
                proposals.append(dict(first=first, stop=end, start_ms=words[first].start,
                                      end_ms=words[end - 1].end, kind="retake",
                                      support=dict(later=late, later_stop=continuation + 1,
                                                   issues=0, score=1.0, restart_corroborated=True)))
                break
    return proposals


def recover_repeated_introductions(words, groups, pack, edges):
    """Match the same presenter's introduction within the opening of one case."""
    proposals = []
    for case in pack["cases"]:
        number = case["case"]
        start, stop = edges[number - 1:number + 1]
        openings = defaultdict(list)
        for row in groups[number]:
            a, b = row["first"], row["stop"]
            if a - start > 240 or words[a].start - words[start].start > 185_000:
                break
            terms = tuple(t for word in words[a:b] for t in tokens(word))
            if (terms[:2] != ("меня", "зовут") or len(terms) < 8
                    or not any(t.startswith("медиатор") for t in terms)
                    or any(w.text and w.speaker != words[a].speaker for w in words[a:b])):
                continue
            if not safe_join(words, a, b, stop):
                continue
            openings[words[a].speaker, terms].append((a, b))
        for attempts in openings.values():
            if len(attempts) < 2:
                continue
            c, d = attempts[-1]
            for a, b in attempts[:-1]:
                context = message(words, max(start, a - 12), c).lower().replace("ё", "е")
                if not CUES.search(context):
                    continue
                proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                      end_ms=words[b - 1].end, kind="retake",
                                      support=dict(later=c, later_stop=d, issues=0,
                                                   score=1.0, restart_corroborated=True)))
    return proposals

def extend_exact_block_openings(words, cases, edges, decisions):
    """Include a complete repeated lead-in before an already matched passage."""
    starts = {case["case"]: set(case["block_starts"]) for case in cases}
    result = decisions
    count = 0

    def terms(a, b):
        return tuple(token for word in words[a:b] for token in tokens(word))

    for old in reversed(decisions):
        support = old["support"]
        if not support:
            continue
        a, b = old["first"], old["stop"]
        c, d = support["later"], support["later_stop"]
        case = bisect_right(edges, a)
        lower, upper = edges[case - 1:case + 1]
        opening = terms(a, b)
        if len(set(opening)) < 8 or c + b - a > d or terms(c, c + b - a) != opening:
            continue
        for size in range(2, 9):
            x, y = a - size, c - size
            if x < lower or y < b or y not in starts[case]:
                continue
            if x != lower and not words[x - 1].data["text"].rstrip().endswith((".", "!")):
                continue
            if not words[a - 1].data["text"].rstrip().endswith((".", "!")):
                continue
            if max(words[a].start - words[a - 1].end, words[c].start - words[c - 1].end) > 1750:
                continue
            if terms(x, a) != terms(y, c) or not safe_join(words, x, b, upper):
                continue
            speaker = words[a].speaker
            if any(w.text and w.speaker != speaker for w in (*words[x:b], *words[y:c + b - a])):
                continue
            expanded = dict(old, first=x, start_ms=words[x].start,
                            support=dict(support, later=y))
            result, accepted = add_fragments([item for item in result if item is not old], [expanded])
            if accepted:
                count += 1
                break
            result = sorted(result + [old], key=lambda item: item["first"])
    return result, count

def recover_replays_after_confirmed_exchange(words, decisions, deferred, edges):
    """Retry a distant match at the continuation of an already matched exchange."""
    predecessors = {item["stop"]: item for item in decisions if item["support"]}
    proposals = []

    def terms(a, b):
        return tuple(token for word in words[a:b] for token in tokens(word))

    for item in deferred:
        a, b = item["first"], item["stop"]
        previous = predecessors.get(a)
        if previous is None:
            continue
        p = previous["first"]
        if words[p].speaker == words[a].speaker or words[a].start - words[a - 1].end > 1600:
            continue
        if not words[b - 1].data["text"].rstrip().endswith((".", "!")):
            continue
        left = terms(a, b)
        if left and left[0] in {"а", "но", "ну"}:
            left = left[1:]
        head = terms(p, a)
        if len(set(left)) < 5 or len(set(head)) < 4:
            continue
        case_end = edges[item["case"]]
        support = previous["support"]
        x, y = support["later"], support["later_stop"]
        for c in range(max(b, x), y - 3):
            d = c + a - p
            if d >= y or terms(c, d) != head:
                continue
            if (not words[d - 1].data["text"].rstrip().endswith((".", "!"))
                    or words[d].start - words[d - 1].end > 1600
                    or any(w.text and w.speaker != words[p].speaker for w in words[c:d])):
                continue
            for start in range(d, min(d + 4, case_end)):
                stop = start + len(left)
                if (stop > case_end or words[start].start - words[a].start >= 45000
                        or words[start].start >= item["later_start_ms"]):
                    continue
                speech = words[d:stop]
                if (any(w.text and w.speaker != words[a].speaker for w in speech)
                        or any(w.data["text"].rstrip().endswith((".", "!", "?")) for w in words[d:start])
                        or not words[stop - 1].data["text"].rstrip().endswith((".", "!"))
                        or terms(start, stop) != left):
                    continue
                proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                      end_ms=words[b - 1].end, kind="retake",
                                      support=dict(later=d, later_stop=stop, issues=0,
                                                   score=1.0, method="confirmed_exchange")))
    return proposals

RESTART_REQUEST = re.compile(
    r"\b(?:давайте|давай|можно) (?:этот |эту )?"
    r"(?:(?:кусочек|фрагмент|сцену|реплику) )?(?:еще раз|сначала|заново)\b"
)


def recover_short_lines_before_restart(words, decisions, deferred):
    """Match adjacent short lines when a restart repeats their whole sequence."""
    following = {item["first"]: item for item in decisions if item["support"]}
    previous = {item["stop"]: item for item in deferred}
    proposals = []

    def terms(a, b):
        return tuple(token for word in words[a:b] for token in tokens(word))

    for middle in reversed(deferred):
        a, b = middle["first"], middle["stop"]
        head, tail = previous.get(a), following.get(b)
        if head is None or tail is None:
            continue
        p, q = head["first"], tail["stop"]
        speaker = words[p].speaker
        early = words[p:q]
        if (len(early) > 24 or any(w.text and w.speaker != speaker for w in early)
                or not all(words[end - 1].data["text"].rstrip().endswith((".", "!")) for end in (a, b))):
            continue
        spoken = terms(p, q)
        if len(set(spoken)) < 8:
            continue
        exemplar = tail["support"]
        x, y = exemplar["later"], exemplar["later_stop"]
        for c in range(max(q, x - (b - p)), y - (q - p) + 1):
            d = c + q - p
            if (not x <= c + b - p or words[c].start - words[q - 1].end > 100000
                    or any(w.text and w.speaker != speaker for w in words[c:d])
                    or terms(c, d) != spoken):
                continue
            if not RESTART_REQUEST.search(message(words, q, c).lower().replace("ё", "е")):
                continue
            for first, stop in ((p, a), (a, b)):
                late = c + first - p
                late_stop = c + stop - p
                if terms(first, stop) != terms(late, late_stop):
                    continue
                proposals.append(dict(first=first, stop=stop, start_ms=words[first].start,
                                      end_ms=words[stop - 1].end, kind="retake",
                                      support=dict(later=late, later_stop=late_stop,
                                                   issues=0, score=1.0, restart_corroborated=True)))
    return proposals

REFORMULATE_REQUEST = re.compile(
    r"\b(?:можете|можно|давайте|попробуйте) (?:это )?своими словами "
    r"(?:сказать|рассказать|повторить)\b"
)


def recover_short_rehearsed_starts(words, deferred):
    """Confirm a short line through three recordings and a production request."""
    proposals = []

    def terms(a, b):
        return tuple(token for word in words[a:b] for token in tokens(word))

    for item in reversed(deferred):
        a, b = item["first"], item["stop"]
        c, d = item["later"], item["later_stop"]
        left = terms(a, b)
        count = b - a
        if not (3 <= count <= 8 and len(set(left)) >= 3 and c + count + 1 <= d):
            continue
        if not words[b - 1].data["text"].rstrip().endswith((".", "!")):
            continue
        speaker = words[a].speaker
        if (words[c].start - words[a].start > 90000
                or terms(c, c + count) != left
                or any(word.text and word.speaker != speaker for word in (*words[a:b], *words[c:c + count + 1]))):
            continue
        for match in range(c - count - 2, b - 1, -1):
            end = match + count
            if (words[match - 1].speaker == speaker
                    and not words[match - 1].data["text"].rstrip().endswith((".", "!", "?"))):
                continue
            if (any(word.speaker != speaker for word in words[match:end])
                    or terms(match, end) != left):
                continue
            if words[match].start - words[a].start < 2500:
                continue
            around = words[end:c]
            cues = ". ".join(
                " ".join(word.text for word in turn)
                for role, turn in groupby(around, key=lambda word: word.speaker)
                if role != speaker
            )
            if REFORMULATE_REQUEST.search(cues):
                proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                      end_ms=words[b - 1].end, kind="retake",
                                      support=dict(later=c, later_stop=c + count + 1, issues=0,
                                                   score=1.0, restart_corroborated=True)))
                break
    return proposals


def recover_literal_scene_statements(words, scenes, cases):
    """Keep the latest statement with the same wording inside a long replay."""
    bounds = {case["case"]: (set(case["block_starts"]), case["first"], case["stop"]) for case in cases}
    proposals = []

    def terms(a, b):
        return tuple(token for word in words[a:b] for token in tokens(word))

    def repeated_context(a, start, lower):
        before = [stem(t) for t in terms(max(lower, a - 7), a) if len(t) >= 4]
        after = [stem(t) for t in terms(max(lower, start - 9), start) if len(t) >= 4]
        match = SequenceMatcher(None, before, after, autojunk=False).find_longest_match()
        return len(set(before[match.a:match.a + match.size])) >= 2

    def additive_reordering(early, late):
        for marker in ("плюс", "также"):
            if (early.count(marker) == late.count(marker) == 1
                    and tuple(t for t in early if t != marker) == tuple(t for t in late if t != marker)):
                return True
        return False

    for scene in scenes:
        anchors, case_start, case_end = bounds[scene["case"]]
        for link in scene["links"]:
            a, b = link["early_words"]
            c, d = link["late_words"]
            if not words[b - 1].data["text"].rstrip().endswith((".", "!")):
                continue
            standalone = a > case_start and words[a - 1].data["text"].rstrip().endswith((".", "!"))
            if a not in anchors and not standalone:
                continue
            if not safe_join(words, a, b, case_end):
                continue
            early = terms(a, b)
            if not 6 <= len(early) <= 24 or len(set(early)) < 5:
                continue
            if len({word.speaker for word in words[a:b] if word.text}) != 1:
                continue
            for start in range(max(b, c - 3), d):
                stop = start + (b - a)
                if not (a in anchors and stop <= d and early == terms(start, stop)):
                    stop = d
                    if not (standalone and additive_reordering(early, terms(start, stop))
                            and repeated_context(a, start, case_start)):
                        continue
                if not words[stop - 1].data["text"].rstrip().endswith((".", "!")):
                    continue
                if len({word.speaker for word in words[start:stop] if word.text}) != 1:
                    continue
                proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                      end_ms=words[b - 1].end, kind="retake",
                                      support=dict(later=start, later_stop=stop, issues=0,
                                                   score=1.0, verified_scene_replay=True)))
    return proposals


def recover_anchored_chain_openings(words, cases, decisions):
    """Extend a verified restart chain back to an older matching block head."""
    by_start = {item["first"]: item for item in decisions if item["support"]}
    proposals = []

    def terms(a, b):
        return tuple(token for word in words[a:b] for token in tokens(word))

    for case in cases:
        anchors = case["block_starts"]
        starts = set(anchors)
        for middle in reversed(anchors):
            item = by_start.get(middle)
            if item is None:
                continue
            stop = item["stop"]
            support = item["support"]
            latest, latest_stop = support["later"], support["later_stop"]
            if latest not in starts or latest - stop > 12 or not 3 <= stop - middle <= 7:
                continue
            if words[latest].start - words[middle].start > 12000:
                continue
            line_end = latest + stop - middle
            head = terms(middle, stop)
            continuation = terms(stop, min(stop + 3, latest))
            if (line_end > latest_stop or len(set(head)) < 3 or len(continuation) < 3
                    or not any(len(token) >= 5 for token in continuation)
                    or terms(latest, line_end) != head):
                continue
            if not all(words[p - 1].data["text"].rstrip().endswith((".", "!")) for p in (stop, line_end)):
                continue
            speaker = words[middle].speaker
            if (any(word.text and word.speaker != speaker for word in words[latest:line_end])
                    or any(word.text and word.speaker != speaker for word in words[middle:stop + 3])):
                continue
            right = bisect_left(anchors, middle)
            for early in reversed(anchors[:right]):
                if words[middle].start - words[early].start > 330000:
                    break
                end = early + stop - middle
                context_end = min(middle, end + 5)
                if end + 3 > middle:
                    continue
                if not words[end - 1].data["text"].rstrip().endswith((".", "!")):
                    continue
                if (terms(early, end) != head or terms(end, context_end)[:len(continuation)] != continuation
                        or any(word.text and word.speaker != speaker for word in words[early:context_end])
                        or not safe_join(words, early, end, case["stop"])):
                    continue
                proposals.append(dict(first=early, stop=end, start_ms=words[early].start,
                                      end_ms=words[end - 1].end, kind="retake",
                                      support=dict(later=latest, later_stop=line_end, issues=0,
                                                   score=1.0, restart_corroborated=True)))
    return proposals


def recover_resumed_statements(words, pack):
    """Find a complete statement resumed after acknowledgements and a real cut."""
    acknowledgements = {"да", "ага", "угу", "ну", "вот", "хорошо", "понятно", "это"}
    proposals = []

    def terms(a, b):
        return tuple(token for word in words[a:b] for token in tokens(word))

    for case in pack["cases"]:
        lower, upper = case["first"], case["stop"]
        anchors = case["block_starts"]
        if not anchors:
            continue
        turns = turn_starts(words, lower, upper)
        stops = turns[1:] + [upper]
        for i, (a, b) in enumerate(zip(turns, stops)):
            if not words[b - 1].data["text"].rstrip().endswith((".", "!")):
                continue
            early = terms(a, b)
            speaker = words[a].speaker
            if (not 6 <= len(early) <= 16 or sum(len(token) >= 5 for token in set(early)) < 2
                    or not safe_join(words, a, b, upper)
                    or any(word.text and word.speaker != speaker for word in words[a:b])):
                continue
            for c, d in zip(turns[i + 2:i + 6], stops[i + 2:i + 6]):
                if words[c].start - words[b - 1].end > 5500:
                    break
                p = bisect_left(anchors, b)
                if p == len(anchors) or anchors[p] > c or words[c].speaker != speaker:
                    continue
                between = terms(b, c)
                if not 1 <= len(between) <= 9 or not set(between) <= acknowledgements:
                    continue
                if not any(w.text and w.speaker != speaker for w in words[b:c]):
                    continue
                late = terms(c, d)
                if len(late) <= len(early) + 2 or late[:len(early) + 1] != (*early, "и"):
                    continue
                if any(word.text and word.speaker != speaker for word in words[c:d]):
                    continue
                proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                      end_ms=words[b - 1].end, kind="retake",
                                      support=dict(later=c, later_stop=d, issues=0,
                                                   score=1.0, restart_corroborated=True)))
    return proposals


def recover_between_literal_supports(words, decisions, edges):
    """Recover a small gap when both neighboring clauses match literally in order."""
    proposals = []

    def tape(a, b):
        return [(token, index) for index in range(a, b) for token in tokens(words[index])]

    def locate(item, speaker):
        early = tuple(token for token, _ in tape(item["first"], item["stop"]))
        if len(early) < 5 or sum(len(token) >= 4 for token in set(early)) < 2:
            return []
        support = item["support"]
        late = tape(support["later"], support["later_stop"])
        found = []
        for offset in range(len(late) - len(early) + 1):
            part = late[offset:offset + len(early)]
            a, b = part[0][1], part[-1][1] + 1
            if (part == tape(a, b) and tuple(token for token, _ in part) == early
                    and all(not word.text or word.speaker == speaker for word in words[a:b])):
                found.append((a, b))
        return found

    for left, right in zip(decisions, decisions[1:]):
        a, b = left["stop"], right["first"]
        if not 1 <= b - a <= 4 or not left["support"] or not right["support"]:
            continue
        if bisect_right(edges, a) != bisect_right(edges, b):
            continue
        early = tuple(token for token, _ in tape(a, b))
        if not 1 <= len(early) <= 3 or not any(len(token) >= 4 for token in early):
            continue
        speaker = words[a].speaker
        if any(word.text and word.speaker != speaker for word in words[left["first"]:right["stop"]]):
            continue
        if max(words[a].start - words[a - 1].end, words[b].start - words[b - 1].end) > 1600:
            continue
        before = locate(left, speaker)
        after = locate(right, speaker)
        for _, c in before:
            for d, _ in after:
                if not b <= c < d or not 1 <= d - c <= 6:
                    continue
                if max(words[c].start - words[c - 1].end, words[d].start - words[d - 1].end) > 1600:
                    continue
                if any(word.text and word.speaker != speaker for word in words[c:d]):
                    continue
                late = tuple(token for token, _ in tape(c, d))
                adjective_added = (
                    len(early) == 1 and len(late) == 2 and late[1:] == early
                    and len(late[0]) >= 7 and late[0].endswith(("ого", "его"))
                    and late[0] not in {"другого", "никакого", "бывшего", "первого",
                                        "второго", "последнего", "следующего"}
                )
                if late != early and not adjective_added:
                    continue
                proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                      end_ms=words[b - 1].end, kind="retake",
                                      support=dict(later=c, later_stop=d, issues=0,
                                                   score=1.0, verified_scene_replay=True)))
    return proposals
