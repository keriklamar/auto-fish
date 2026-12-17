"""Find and display uncertain matches for semantic review of one transcript."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
import heapq
import json
import re

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from autodd import FILLERS, message, stem, turn_starts
from scene_review import write_case_agenda
from cut_checks import semantic_flags, unmatched_speech, coverage_checks
from clause_review import write_clause_review
from replay_queue import write_replay_queue


def tc(milliseconds):
    seconds, fraction = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{fraction:03}"


@dataclass(frozen=True)
class Match:
    early: int
    late: int
    size: int
    score: float


def word_features(words, sizes):
    raw = [word.text for word in words]
    stems = [stem(word.text) if word.text not in FILLERS else "" for word in words]
    for size in sizes:
        if size in (6, 12):
            vec = TfidfVectorizer(analyzer="char", ngram_range=(3, 5), sublinear_tf=True,
                                  dtype=np.float32)
            terms = raw
        else:
            vec = TfidfVectorizer(tokenizer=str.split, token_pattern=None,
                                  lowercase=False, ngram_range=(1, 2), sublinear_tf=True,
                                  dtype=np.float32)
            terms = stems
        try:
            yield size, vec.fit_transform(" ".join(terms[i:i+size]) for i in range(len(words)))
        except ValueError as exc:
            if "empty vocabulary" not in str(exc):
                raise


def recurring_phrases(words, a, b):
    normalized = [(i,stem(words[i].text)) for i in range(a,b)
                  if words[i].text and words[i].text not in FILLERS]
    postings = defaultdict(list)
    for width in (2,3,4):
        for i in range(len(normalized)-width+1):
            terms=tuple(term for _,term in normalized[i:i+width])
            if sum(len(term)>=4 or term.isdigit() for term in terms) < 2:
                continue
            if width==2 and any(len(term)<5 for term in terms):
                continue
            first,last=normalized[i][0],normalized[i+width-1][0]
            if words[last].start-words[first].start <= 3500:
                postings[terms].append((first,last+1))
    for terms, occurrences in postings.items():
        if not 2 <= len(occurrences) <= 8:
            continue
        for position,(late,late_end) in enumerate(occurrences[1:],1):
            right={stem(w.text) for w in words[late:min(late_end+14,b)] if len(w.text)>=4}
            for first,stop in occurrences[:position]:
                gap=words[late].start-words[first].start
                if stop>late or gap<2200:
                    continue
                left_end=min(stop+14,late)
                left={stem(w.text) for w in words[first:left_end] if len(w.text)>=4}
                overlap=len(left&right)/max(len(left|right),1)
                width=len(terms)
                if width==2 and overlap<.22:
                    continue
                score=.28+width*.057+overlap*.3
                if gap<33000:
                    score+=.025
                yield Match(first,late,max(6,stop-first+8),score)


def nearby_restarts(words, a, b, anchors):
    """Find short, repeated starts that longer similarity windows can miss."""
    seeds = set(turn_starts(words,a,b)) | set(anchors)
    indexed = [i for i in range(a,b) if words[i].text and words[i].text not in FILLERS]
    items = [stem(words[i].text) for i in indexed]
    starts = defaultdict(list)
    for k,i in enumerate(indexed[:-3]):
        key = tuple(items[k:k+3])
        if len(set(key)) < 3 or words[indexed[k+3]].end-words[i].start > 3700:
            continue
        prior = starts[key]
        if i in seeds or i-1 in seeds or i-2 in seeds:
            for j in reversed(prior):
                early = indexed[j]
                if words[i].start-words[early].start > 22000:
                    break
                if k-j < 4 or words[i].speaker != words[early].speaker:
                    continue
                left, right = items[j:min(j+8,k)],items[k:k+8]
                blocks = SequenceMatcher(None,left,right,autojunk=False).get_matching_blocks()
                shared = [left[block.a+n] for block in blocks for n in range(block.size)]
                if len(shared)>=4 and sum(len(term)>=4 for term in set(shared))>=2:
                    yield Match(early,i,8,.83 if left[:4]==right[:4] else .72)
        prior.append(k)

def candidate_pairs(words, a, b, anchors, features, previous):
    if b-a < 10:
        return []
    turns = turn_starts(words, a, b)
    seeds = set(turns) | set(anchors)
    indices = np.arange(a,b)
    # Search several words on either side of the anchor to accommodate truncated speech and ASR.
    queries = sorted({i+shift for i in seeds for shift in range(-2, 6)
                      if a < i+shift < b and words[i+shift].text})
    if not queries:
        return []
    near_turn = np.zeros(b-a, dtype=np.float32) + .89
    near_cut = np.ones(b-a, dtype=np.float32)
    for i in seeds:
        near_turn[max(0,i-a-2):i-a+5] = 1
    for i in anchors:
        near_cut[max(0,i-a-2):i-a+6] = 1.07
    strengths = {6: .78, 12: .93, 18: 1.0, 30: 1.03}
    speaker = np.array([w.speaker for w in words[a:b]])
    times = np.array([w.start for w in words[a:b]])
    candidates = list(recurring_phrases(words,a,b))
    candidates.extend(Match(h["first"],h["later"],max(6,min(30,h["stop"]-h["first"])),
                            min(h["score"]*.96,.91))
                      for h in previous if a<=h["first"]<h["later"]<b)
    for stop in range(len(queries), 0, -72):
        q = queries[max(0, stop-72):stop]
        qidx = np.array(q)
        strengths_by_pair = np.zeros((len(q),b-a), dtype=np.float32)
        lengths = np.zeros_like(strengths_by_pair,dtype=np.int16)
        for size,vectors in features:
            scores = (vectors[q] @ vectors[a:b].T).toarray()
            mask = (indices[None,:]+size<=qidx[:,None]) & (qidx[:,None]+size<=b)
            scores[~mask]=0
            scores *= strengths[size]
            better = scores>strengths_by_pair
            strengths_by_pair[better]=scores[better]
            lengths[better]=size
        strengths_by_pair *= near_turn[None,:]
        strengths_by_pair *= near_cut[qidx[:,None]-a]
        strengths_by_pair *= np.where(speaker[qidx[:,None]-a]==speaker[None,:],1,.93)
        # Nearby restarts have useful evidence in addition to lexical similarity.
        strengths_by_pair *= np.where(times[qidx[:,None]-a]-times[None,:] < 33000, 1.08, 1.0)
        for j, score_row, size_row in zip(q, strengths_by_pair, lengths):
            for _ in range(3):
                index = int(np.argmax(score_row))
                score = float(score_row[index])
                if score < .41:
                    break
                candidates.append(Match(index+a,j,int(size_row[index]),score))
                score_row[max(0,index-7):index+8]=0

    # Collapse the sliding windows for one pair, while retaining distinct earlier attempts.
    chosen = []
    occupied = set()
    secondary = set()
    for hit in heapq.nlargest(min(len(candidates), 3400), candidates, key=lambda x:x.score):
        cell = (hit.early // 10, hit.late // 10)
        if cell in occupied:
            # Keep another late window where a different attempt may start.
            # Do not let sliding windows repeat every word of an existing match.
            if hit.score < .62 or cell in secondary:
                continue
            if any(abs(hit.early-other.early) <= 8 and abs(hit.late-other.late) <= 8
                   for other in chosen):
                continue
            secondary.add(cell)
        chosen.append(hit)
        occupied.update((i,j) for i in range(cell[0]-1, cell[0]+2)
                        for j in range(cell[1]-1, cell[1]+2))
    # Keep compact restarts even if a longer window covers a nearby pair.
    coordinates = {(hit.early,hit.late) for hit in chosen}
    for hit in nearby_restarts(words,a,b,anchors):
        if not any((hit.early+di,hit.late+dj) in coordinates
                   for di in (-1,0,1) for dj in (-1,0,1)):
            chosen.append(hit)
            coordinates.add((hit.early,hit.late))
    return sorted(chosen,key=lambda hit:hit.score,reverse=True)


def term_list(words, seen, first, stop):
    unique = []
    for i in range(first,stop):
        word = words[i].text
        if word and word not in FILLERS and stem(word) not in seen and (
            len(word) >= 4 or any(c.isdigit() for c in word)
        ) and word not in unique:
            unique.append(word)
    return unique[:20]


def audit_ranges(words, edits):
    entries = []
    for e in edits:
        a,b,j,k=(e[x] for x in ("first","stop","later","later_stop"))
        early=message(words,a,b)
        late=message(words,j,k)
        cover={stem(w.text) for w in words[j:k] if w.text}
        diff=term_list(words,cover,a,b)
        early_numbers=re.findall(r"\d+", early)
        late_numbers=re.findall(r"\d+",late)
        kind=e.get("kind","retake")
        entries.append(dict(case=e["case"], kind=kind, first=a, stop=b, later=j, later_stop=k,
                            start_ms=e["start_ms"], end_ms=e["end_ms"],
                            semantic_flags=semantic_flags(words,a,b,j,k),
                            unmatched_speech=unmatched_speech(words,a,b,j,k) if kind=="retake" else [],
                            coverage_note=e.get("coverage_note",""),
                            early=early, later_text=late, early_only_terms=diff,
                            changed_numbers=early_numbers!=late_numbers,
                            earlier_turn_boundaries=sum(words[i].speaker!=words[i-1].speaker
                                                        for i in range(a+1,b)),
                            before=message(words,max(0,a-14),a),
                            after=message(words,b,min(len(words),b+17))))
        item = entries[-1]
        item["detail_checks"] = coverage_checks(words,item) if kind=="retake" else []
        item["detail_evidence"] = e.get("detail_evidence",{})
    return entries


def write_case(folder, words, case, a, b, anchors, hits):
    turns = turn_starts(words,a,b)
    turn_edges=sorted(set(turns)|set(anchors))
    number=f"{case:02d}"
    block_file=folder/f"case-{number}-transcript.txt"
    lines=[f"Дело {case}, интервалы слов [{a}, {b}). Таймкоды WITHOUT REZH.",
           "Срезы и речевые границы перечислены отдельно. Индекс справа в диапазоне исключён.", ""]
    roles={speaker:index for index,speaker in enumerate(dict.fromkeys(w.speaker for w in words[a:b]),1)}
    for left,right in zip(turn_edges,turn_edges[1:]+[b]):
        edge="стык" if left in anchors else "речь"
        content=message(words,left,right)
        if content:
            lines.append(f"[{left}:{right}) {tc(words[left].start)} {edge} Г{roles[words[left].speaker]} {content}")
    block_file.write_text("\n".join(lines)+"\n",encoding="utf-8-sig")

    def surrounding(i,size,end_limit):
        # Take nearby turn at the left, while keeping the raw anchor within it.
        left=turn_edges[bisect_right(turn_edges,i)-1]
        start=max(left,i-15)
        last=min(end_limit,i+size+23)
        edge=bisect_left(turn_edges,last)
        if edge < len(turn_edges):
            last=min(end_limit,turn_edges[edge],i+size+38)
        return start,last

    rows=[]
    for rank,hit in enumerate(hits,1):
        ea,eb=surrounding(hit.early,hit.size,hit.late)
        la,lb=surrounding(hit.late,hit.size,b)
        late_terms={stem(w.text) for w in words[la:lb] if w.text}
        rows.append(dict(rank=rank,early=hit.early,late=hit.late,early_range=[ea,eb],
                         late_range=[la,lb],score=round(hit.score,3),
                         earlier_ms=words[hit.early].start,later_ms=words[hit.late].start,
                         early_text=message(words,ea,eb),late_text=message(words,la,lb),
                         early_only_terms=term_list(words,late_terms,ea,eb)))
    text=[f"Дело {case}. Группы для разбора. Сходство служит подсказкой, решение о вырезе принимает проверяющий.",
          "Числа в квадратных скобках — индексы слов, справа граница исключена.",
          "Сначала проверьте наиболее сильные группы, затем пройдите оставшиеся опоры по транскрипту справа налево.", ""]
    for row in rows:
        a1,b1=row["early_range"]
        a2,b2=row["late_range"]
        text.extend([f'#{row["rank"]} сходство {row["score"]:.2f} | опоры {row["early"]} → {row["late"]}',
                     f'  раньше [{a1}:{b1}) {tc(words[a1].start)} | {row["early_text"]}',
                     f'  позже  [{a2}:{b2}) {tc(words[a2].start)} | {row["late_text"]}',
                     "  Ранние слова вне позднего окна: "+", ".join(row["early_only_terms"]), ""])
    (folder/f"case-{number}-matches.txt").write_text("\n".join(text),encoding="utf-8-sig")
    return rows


def write_review_pack(folder, words, boundaries, cuts, source_hash, prior, reviewed=None):
    folder.mkdir(parents=True,exist_ok=True)
    time=[word.start for word in words]
    mapped={bisect_left(time,cut) for cut in cuts}
    features=list(word_features(words,(6,12,18,30)))
    report={"input_sha256":source_hash,"cases":[],"has_cut_map":bool(cuts),
            "is_residual":reviewed is not None}
    for case,(a,b) in enumerate(zip(boundaries,boundaries[1:]),1):
        anchors=sorted(i for i in mapped if a<=i<b)
        pairs=candidate_pairs(words,a,b,anchors,features,prior)
        rows=write_case(folder,words,case,a,b,anchors,pairs)
        exchanges,stops=write_case_agenda(folder,words,case,a,b,rows,reviewed or [],tc)
        clauses,similar_clauses=write_clause_review(folder,case,words,a,b,anchors,rows,reviewed or [],tc)
        queue=write_replay_queue(folder,case,words,a,b,anchors,rows,reviewed or [],tc)
        report["cases"].append({"case":case,"queue":queue,"first":a,"stop":b,"candidates":rows,"clauses":clauses,"similar_clauses":similar_clauses,
                                "exchanges":exchanges,"production_stops":stops})
    (folder/"matches.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"review_cases":len(report["cases"]),
                      "review_pairs":sum(len(c["candidates"]) for c in report["cases"]),
                      "multi_turn_groups":sum(len(c["exchanges"]) for c in report["cases"])}))
