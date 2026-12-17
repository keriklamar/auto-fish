"""Private W-only experiment: align complete speech units before proposing replays."""
import argparse
from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
import json
from pathlib import Path
import re

from autodd import digest, message, partition, read_transcript, stem, turn_starts

STOP = frozenset("а и в во к ко у о об с со не на по за из мы вы ты я ну да вот это то так же бы уже что как".split())
RESTART = re.compile(r"еще раз|с самого начала|давайте (?:начнем|сначала|заново)|можно (?:сначала|заново)|с какого момента|где я остановил")
CONTENT = re.compile(r"[а-яa-z0-9]+")


def fact_conflicts(early, later):
    """Report changed quantities and negated content words for editorial review."""
    left, right = CONTENT.findall(early.lower().replace("ё","е")), CONTENT.findall(later.lower().replace("ё","е"))
    quantities = lambda parts: tuple(token for token in parts if token.isdigit())
    def content(parts):
        return {stem(t) for t in parts if t not in STOP}
    def negated(parts):
        return {stem(b) for a,b in zip(parts,parts[1:]) if a=="не" and b not in STOP}
    left_negative, right_negative = negated(left), negated(right)
    common = content(left)&content(right)
    errors = []
    if quantities(left)!=quantities(right) and (quantities(left) or quantities(right)):
        errors.append("number_difference")
    if (left_negative ^ right_negative)&common:
        errors.append("polarity_difference")
    return errors

def select_replays(words, boundaries):
    """Return possible replays and their unresolved speech for separate evaluation."""
    report = []
    for case,(first,stop) in enumerate(zip(boundaries,boundaries[1:]),1):
        edges = turn_starts(words,first,stop)+[stop]
        units = [(a,b) for a,b in zip(edges,edges[1:]) if any(w.text for w in words[a:b])]
        terms = [
            tuple(stem(t) for w in words[a:b] for t in CONTENT.findall(w.text) if t not in STOP)
            for a,b in units
        ]
        terms_set = [set(t) for t in terms]
        lookup = defaultdict(list)
        for i, bag in enumerate(terms_set):
            for token in bag:
                lookup[token].append(i)

        @lru_cache(maxsize=16384)
        def similarity(i,j):
            x,y = terms[i],terms[j]
            if min(len(x),len(y))<2 or len(terms_set[i]&terms_set[j])<2:
                return 0
            shared = sum(m.size for m in SequenceMatcher(None,x,y,autojunk=False).get_matching_blocks())
            return 2*shared/(len(x)+len(y))

        def align(i,j):
            # Grow two chronological passages around a strong first match.
            # Unexplained units stay visible and are never treated as proof of coverage.
            k,l = i,j
            links = []
            while k < min(j,i+8) and l < min(len(units),j+9):
                options = [(similarity(x,y) - .12*((x-k)+(y-l)),x,y)
                           for x in range(k,min(j,k+3)) for y in range(l,min(len(units),l+3))]
                score,x,y = max(options,key=lambda row:(row[0],-row[1],-row[2]))
                if score<.44 or (not links and (x!=i or y!=j)):
                    break
                links.append((x,y,similarity(x,y)))
                k,l = x+1,y+1
            return links

        occupied = set()
        for j in range(len(units)-1,-1,-1):
            evidence = defaultdict(int)
            for token in terms_set[j]:
                if len(lookup[token]) <= 70:
                    for i in lookup[token]:
                        if i < j:
                            evidence[i] += 1
            ranked = sorted(((similarity(i,j),i) for i,count in evidence.items() if count>=2),
                            reverse=True)
            for score,i in ranked[:16]:
                if score<.56 or (i,j) in occupied:
                    continue
                links = align(i,j)
                if not links:
                    continue
                a,b = units[i][0],units[links[-1][0]][1]
                c,d = units[j][0],units[links[-1][1]][1]
                cue = c-b<=70 and RESTART.search(" ".join(w.text for w in words[b:c]))
                multi = len(links)>=2 and sum(len(terms[x]) for x,_,_ in links)>=8
                local = words[c].start-words[b-1].end<=20_000
                if not (multi or (score>=.68 and (local or cue))):
                    continue
                for x,y,_ in links:
                    occupied.add((x,y))
                linked = {x:y for x,y,_ in links}
                report.append(dict(case=case,first=a,stop=b,later=c,later_stop=d,
                                   start_ms=words[a].start,end_ms=words[b-1].end,
                                   strength=round(sum(z for _,_,z in links),3),
                                   cue=bool(cue),early=message(words,a,b),late=message(words,c,d),
                                   differences=fact_conflicts(message(words,a,b),message(words,c,d)),
                                   units=[dict(early=list(units[x]),later=list(units[linked[x]]) if x in linked else [],
                                               early_text=message(words,*units[x]),
                                               late_text=message(words,*units[linked[x]]) if x in linked else "")
                                          for x in range(i,links[-1][0]+1)]))
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input",type=Path)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    _,words = read_transcript(args.input)
    boundaries = partition(words)
    rows = select_replays(words,boundaries)
    out = dict(input_sha256=digest(args.input),case_word_indices=boundaries,candidates=rows)
    args.output.parent.mkdir(exist_ok=True,parents=True)
    args.output.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8")
    print(len(boundaries)-1,len(rows),digest(args.output))


if __name__=="__main__":
    main()
