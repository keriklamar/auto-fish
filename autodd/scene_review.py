"""Review multi-turn replays and production interruptions; never emits edit decisions."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import heapq
import re

from autodd import message, turn_starts

CUES = re.compile(
    r"еще раз|с самого начала|давайте сначала|можно сначала|давайте заново|"
    r"как там дальше|где мы остановил|перепишем|повторите|повторить|"
    r"без разрывов|какая фраза|какой кусочек|можно продолжать|"
    r"сбил[а-я]*|репетир[а-я]*|микрофон|монтир[а-я]*|"
    r"(?:не )?видно в кадре|втор[а-я]+ камер[а-я]*|начинаем с"
)


@dataclass(frozen=True)
class Link:
    early: int
    late: int
    weight: float


def links_for(words, a, b, pairs):
    turns = turn_starts(words,a,b)
    grouped = {}
    for pair in pairs:
        left, right = pair["early"], pair["late"]
        i = bisect_right(turns,left)-1
        j = bisect_right(turns,right)-1
        if i >= j:
            continue
        previous = grouped.get((i,j))
        if previous is None or pair["score"] > previous.weight:
            grouped[i,j] = Link(left,right,pair["score"])
    return sorted(grouped.values(), key=lambda p:(p.early,p.late)), turns


def aligned_exchanges(words, a, b, pairs):
    links, turns = links_for(words,a,b,pairs)
    if not links:
        return [],turns
    left_indices = [link.early for link in links]
    best=[0.0]*len(links)
    parent=[None]*len(links)
    for position, link in enumerate(links):
        best[position] = link.weight
        first = bisect_left(left_indices,link.early-93,0,position)
        last = bisect_right(left_indices,link.early-9,first,position)
        for previous in range(first,last):
            prev=links[previous]
            jump_early=link.early-prev.early
            jump_late=link.late-prev.late
            if not (9<=jump_late<=96 and link.early+5<prev.late and
                    max(jump_early,jump_late)<=3*min(jump_early,jump_late)+9):
                continue
            value=best[previous]+link.weight-.10-.003*abs(jump_early-jump_late)
            if value>best[position]:
                best[position]=value
                parent[position]=previous

    def turn_begin(index):
        return turns[bisect_right(turns,index)-1]

    def turn_end(index):
        k=bisect_right(turns,index)
        return turns[k] if k<len(turns) else b

    results=[]
    occupied=[]
    for last in heapq.nlargest(min(len(links),220),range(len(links)),key=best.__getitem__):
        if parent[last] is None:
            continue
        chain=[]
        cursor=last
        while cursor is not None:
            chain.append(links[cursor])
            cursor=parent[cursor]
        chain.reverse()
        first, end=chain[0],chain[-1]
        early_start=turn_begin(first.early)
        late_start=turn_begin(first.late)
        early_end=min(late_start,turn_end(end.early))
        late_end=turn_end(end.late)
        if early_start>=early_end or late_start>=late_end:
            continue
        if any(min(early_end,x2)-max(early_start,x1)>.55*min(early_end-early_start,x2-x1)
               and min(late_end,y2)-max(late_start,y1)>.55*min(late_end-late_start,y2-y1)
               for x1,x2,y1,y2 in occupied):
            continue
        occupied.append((early_start,early_end,late_start,late_end))
        hits=[dict(early=[turn_begin(link.early),turn_end(link.early)],
                   late=[turn_begin(link.late),turn_end(link.late)],
                   anchor=[link.early, link.late]) for link in chain]
        early_turns=[(x,turn_end(x)) for x in turns if early_start<=x<early_end]
        unexplained=[(x,min(y,early_end)) for x,y in early_turns
                     if not any(start==x for start,end in (h["early"] for h in hits))
                     and message(words,x,min(y,early_end))]
        results.append(dict(early=[early_start,early_end],late=[late_start,late_end],
                            links=hits,unmatched_early=unexplained,score=round(best[last],3)))
        if len(results)>=34:
            break
    return results,turns


def long_scene_candidates(words, cases, edits):
    """Expose long, ordered matches with substantial early speech still present."""
    removed = {i for edit in edits for i in range(edit["first"], edit["stop"])}
    queue = []
    for case in cases:
        pairs = [pair for pair in case["candidates"] if pair["score"] >= .55]
        exchanges, _ = aligned_exchanges(words, case["first"], case["stop"], pairs)
        for exchange in exchanges:
            a, b = exchange["early"]
            c, d = exchange["late"]
            anchors = exchange["links"]
            if (len(anchors) < 6 or min(words[b - 1].end - words[a].start,
                                        words[d - 1].end - words[c].start) < 45000):
                continue
            speech = sum(word.end - word.start for i, word in enumerate(words[a:b], a)
                         if word.text and i not in removed)
            if speech < 20000:
                continue
            links = []
            for hit in anchors:
                x, y = hit["anchor"]
                lhs, rhs = hit["early"], hit["late"]
                links.append({"early_ms": words[x].start, "late_ms": words[y].start,
                              "early_words": lhs, "late_words": rhs,
                              "early_text": message(words, *lhs), "late_text": message(words, *rhs),
                              "same_speaker_label": words[x].speaker == words[y].speaker})
            queue.append({"case": case["case"], "early_ms": [words[a].start, words[b - 1].end],
                          "late_ms": [words[c].start, words[d - 1].end],
                          "early_speech_still_present_ms": speech, "links": links})
    return sorted(queue, key=lambda group: group["early_speech_still_present_ms"], reverse=True)


def production_gaps(words,a,b,turns):
    hits=[]
    for start,stop in zip(turns,turns[1:]+[b]):
        cue=CUES.search(" ".join(w.text for w in words[start:stop]))
        pause=words[start].start-words[start-1].end if start>a else 0
        if cue or pause>=7500:
            hits.append(dict(first=start,stop=stop,
                             pause_ms=pause, cue=cue.group() if cue else ""))
    return hits


def replay_families(rows):
    by_late=[]
    for row in sorted(rows,key=lambda r:r["late"]):
        if not by_late or row["late"]-by_late[-1][0]["late"]>12:
            by_late.append([])
        by_late[-1].append(row)
    result=[]
    for group in by_late:
        attempts=[]
        for item in sorted(group,key=lambda r:-r["score"]):
            if all(abs(item["early"]-entry["early"])>12 for entry in attempts):
                attempts.append(item)
        if len(attempts)>=2:
            result.append(attempts)
    return sorted(result,key=lambda g:(len(g),sum(x["score"] for x in g)/len(g)),reverse=True)[:28]


def remaining_edge_gaps(words, edits, a, b):
    results=[]
    used=sorted((e["start_ms"],e["end_ms"]) for e in edits if a<=e["first"]<b)
    for edit in edits:
        first,stop=edit["first"],edit["stop"]
        if not a<=first<stop<b:
            continue
        windows=[]
        if first>a:
            windows.append((first-1,words[first-1].end,edit["start_ms"]))
        windows.append((stop-1,edit["end_ms"],words[stop].start))
        for after,left,right in windows:
            if right-left<350 or any(lo<right and left<hi for lo,hi in used):
                continue
            results.append((right-left,after,left,right,first,stop))
    return sorted(set(results),reverse=True)


def write_case_agenda(folder, words, case, a, b, pairs, edits, tc):
    exchanges,turns=aligned_exchanges(words,a,b,pairs)
    gaps=production_gaps(words,a,b,turns)
    drops={i for e in edits if a<=e["first"]<b for i in range(e["first"],e["stop"])}

    def overlap(first, stop):
        return round(sum(words[i].end-words[i].start for i in range(first,stop)
                         if words[i].text and i not in drops)/1000,2)

    def transcript(first,stop):
        return f"[{first}:{stop}) {tc(words[first].start)} | {message(words,first,stop)}"

    name=f"case-{case:02d}-agenda.txt"
    output=["Сначала группы с несколькими совпадениями по ходу разговора. Вывод предназначен для смысловой проверки.",
            "На повторном проходе «осталось» показывает речевое время раннего окна вне плана.",
            "Отсутствие лексической опоры не доказывает уникальность или повтор. Проверяйте ответы и условия.", ""]
    for i, exchange in enumerate(exchanges,1):
        ea,eb=exchange["early"]
        la,lb=exchange["late"]
        remaining=overlap(ea,eb)
        if edits and remaining<.4:
            continue
        output.extend([f"Группа {i}. Совпадений по порядку: {len(exchange['links'])}. Осталось ранней речи: {remaining:.2f} с.",
                       f"  Раньше {transcript(ea,eb)}",f"  Позже  {transcript(la,lb)}"])
        for x,y in exchange["unmatched_early"]:
            if not edits or overlap(x,y)>=.3:
                output.append("  Проверить отдельно "+transcript(x,y))
        output.append("")
    output.extend(["Паузы и возможные съёмочные перебивки.",
                   "Проверьте, где перед ними оборвался дубль и чем сцена возобновилась. Технический текст может соседствовать с уникальной репликой.",""])
    for item in gaps:
        i,j=item["first"],item["stop"]
        if edits and overlap(i,j)<.25 and not item["pause_ms"]:
            continue
        k=bisect_left(turns,i)
        left=turns[max(0,k-1)]
        right=turns[min(len(turns)-1,k+2)] if k+2<len(turns) else b
        output.extend([f'  Пауза {item["pause_ms"]/1000:.2f} с, признак «{item["cue"]}»',
                       f"  Контекст {transcript(left,right)}",""])
    if edits:
        covered=set()
        singles=[]
        for pair in pairs:
            if pair["early"] in drops or pair["late"] in drops or pair["score"]<.48:
                continue
            first,stop=pair["early_range"]
            key=pair["early"]//24
            if key in covered or overlap(first,stop)<.8:
                continue
            covered.add(key)
            singles.append(pair)
        output.extend(["Оставшиеся одиночные опоры.",
                       "Оба слова-опоры сохранились. Часть слов вокруг них могла быть вырезана.", ""])
        for pair in singles[:22]:
            output.append("  Раньше "+transcript(*pair["early_range"]))
            output.append("  Позже  "+transcript(*pair["late_range"]))
        output.append("")
    if edits:
        output.extend(["Паузы рядом с вырезами.",
                       "Проверьте контекст и границы съёмочной остановки. Обычная пауза остаётся в диалоге.", ""])
        for length,after,left,right,first,stop in remaining_edge_gaps(words,edits,a,b):
            output.append(
                f"  После слова {after} | {tc(left)}–{tc(right)} | {length/1000:.2f} с "
                f"| рядом с вырезом [{first}:{stop})")
    (folder/name).write_text("\n".join(output)+"\n",encoding="utf-8-sig")
    return exchanges,gaps
