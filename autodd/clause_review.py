"""Locate repeatable clauses within mixed dialogue for editorial review."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from difflib import SequenceMatcher

from autodd import message, stem, turn_starts
from cut_checks import semantic_flags

MIN_MATCH = 5


def clause_edges(words, a, b, anchors):
    edges = set(turn_starts(words, a, b)) | set(anchors) | {b}
    for i in range(a + 1, b):
        if words[i].text and words[i - 1].data["text"].rstrip().endswith((",", ";", ":")):
            edges.add(i)
    return sorted(edges)


def clause_matches(words, a, b, anchors, rows, edits):
    edges = clause_edges(words, a, b, anchors)
    # Keep function words and numbers. Dropping them would hide changes in meaning.
    indices = [i for i in range(a, b) if words[i].text]
    terms = [stem(words[i].text) if len(words[i].text) >= 5 else words[i].text for i in indices]
    removed = {i for edit in edits for i in range(edit["first"], edit["stop"])}
    bounds = {edge: bisect_left(indices, edge) for edge in edges}
    windows = set()
    for row in rows:
        first, stop = row["early_range"]
        later, end = row["late_range"]
        first = edges[max(0, bisect_right(edges, first) - 1)]
        stop = min(row["late"], edges[min(len(edges) - 1, bisect_left(edges, stop))])
        later = max(stop, edges[max(0, bisect_right(edges, later) - 1)])
        end = edges[min(len(edges) - 1, bisect_left(edges, end))]
        windows.add((first, stop, later, end))
    prefixes = defaultdict(list)
    for i in range(len(terms) - MIN_MATCH + 1):
        prefixes[tuple(terms[i:i + MIN_MATCH])].append(i)
    for first, stop in zip(edges, edges[1:]):
        x, y = bounds[first], bounds[stop]
        if y - x < MIN_MATCH:
            continue
        key = tuple(terms[x:x + MIN_MATCH])
        occurrences = prefixes[key]
        if len(occurrences) > 14:
            continue
        for other in occurrences:
            if other < y or terms[x:y] != terms[other:other + y - x]:
                continue
            if len(set(terms[x:y])) < 4:
                continue
            later = indices[other]
            end = edges[bisect_right(edges, indices[other + y - x - 1])]
            windows.add((first, stop, later, end))
    matches = {}
    for first, stop, later, end in windows:
        x, y = bounds[first], bisect_left(indices, stop)
        u, v = bisect_left(indices, later), bounds[end]
        # Bound difficult ASR windows and leave context to the transcript.
        y, v = min(y, x + 110), min(v, u + 125)
        if min(y - x, v - u) < MIN_MATCH:
            continue
        for match in SequenceMatcher(None, terms[x:y], terms[u:v], autojunk=False).get_matching_blocks():
            if match.size < MIN_MATCH:
                continue
            start = bisect_left(edges, indices[x + match.a])
            last = indices[x + match.a + match.size - 1]
            for p, q in zip(edges[start:], edges[start + 1:]):
                if p > last or q > stop:
                    break
                left, right = bounds[p], bounds[q]
                if not x + match.a <= left <= right <= x + match.a + match.size or right - left < MIN_MATCH:
                    continue
                other = u + match.b + left - x - match.a
                l, h = indices[other], indices[other + right - left - 1] + 1
                if any(i in removed for i in range(p, q)) or any(i in removed for i in range(l, h)):
                    continue
                if len({words[i].speaker for i in range(p, q) if words[i].text}) != 1:
                    continue
                if any(words[i].speaker != words[p].speaker for i in range(l, h) if words[i].text):
                    continue
                if p != indices[left]:
                    continue
                if semantic_flags(words, p, q, l, h):
                    continue
                key = (p, q, l, h)
                if key in matches:
                    continue
                prev = edges[max(0, bisect_left(edges, p) - 1)]
                following = edges[min(len(edges) - 1, bisect_right(edges, q))]
                matches[key] = dict(first=p, stop=q, later=l, later_stop=h,
                                    start_ms=words[p].start, end_ms=words[q - 1].end,
                                    later_ms=words[l].start,
                                    nearby=words[l].start - words[q - 1].end <= 45000,
                                    anchored=any(l - 4 <= edge <= l + 2 for edge in anchors),
                                    early_text=message(words,p,q), late_text=message(words,l,h),
                                    before=message(words,max(prev,p-16),p),
                                    after=message(words,q,min(following,q+16)))
    grouped = defaultdict(list)
    for row in matches.values():
        grouped[row["first"], row["stop"]].append(row)
    result = []
    for variants in grouped.values():
        # Keep distinct alternatives: the latest lexical hit can be a natural repetition.
        variants.sort(key=lambda hit: hit["later"], reverse=True)
        for hit in variants[:1]:
            hit["alternatives"] = [dict(later=alt["later"],later_stop=alt["later_stop"],
                                        later_ms=alt["later_ms"])
                                   for alt in variants[1:4]]
            result.append(hit)
    return sorted(result, key=lambda hit: (hit["later"], hit["first"]), reverse=True)


def similar_clauses(words, a, b, anchors, rows, edits):
    edges = clause_edges(words, a, b, anchors)
    removed = {i for edit in edits for i in range(edit["first"], edit["stop"])}
    clauses = {}
    for p, q in zip(edges, edges[1:]):
        if any(i in removed for i in range(p, q)):
            continue
        terms = tuple(stem(w.text) for w in words[p:q] if w.text)
        if 5 <= len(terms) <= 35:
            clauses[p] = (q, terms)
    results = {}
    visited = set()
    for row in rows:
        first, stop = row["early_range"]
        later, end = row["late_range"]
        early_edges = edges[max(0,bisect_right(edges,first)-1):bisect_left(edges,stop)]
        late_edges = edges[max(0,bisect_right(edges,later)-1):bisect_left(edges,end)]
        for p in early_edges:
            if p not in clauses:
                continue
            q, left = clauses[p]
            for l in late_edges:
                if (p, l) in visited or l not in clauses or q > l:
                    continue
                visited.add((p,l))
                h, right = clauses[l]
                if left == right or max(len(left),len(right)) > 1.65 * min(len(left),len(right)):
                    continue
                if words[p].speaker != words[l].speaker and row["score"] < .67:
                    continue
                score = SequenceMatcher(None,left,right,autojunk=False).ratio()
                if score < .63:
                    continue
                flags = semantic_flags(words,p,q,l,h)
                candidate = dict(first=p,stop=q,later=l,later_stop=h,
                                 start_ms=words[p].start,end_ms=words[q-1].end,
                                 later_ms=words[l].start, score=round(score,3),
                                 early_text=message(words,p,q),late_text=message(words,l,h),
                                 early_only_terms=sorted(set(left)-set(right)),
                                 semantic_flags=flags)
                if p not in results or (candidate["score"], l) > (results[p]["score"], results[p]["later"]):
                    results[p] = candidate
    return sorted(results.values(),key=lambda row:(row["later"],row["first"]),reverse=True)

def write_clause_review(folder, case, words, a, b, anchors, rows, edits, tc):
    matches = clause_matches(words, a, b, anchors, rows, edits)
    similar = similar_clauses(words, a, b, anchors, rows, edits)
    path = folder / f"case-{case:02d}-clauses.txt"
    output = [
        "Совпадающие части реплик справа налево. Проверьте, где был переснят один и тот же ход диалога.",
        "Изменившиеся части остаются за пределами подсказки. Перед решением прочтите весь ранний и поздний обмен.",
        "Проверьте оставшийся текст на месте склейки. Сходство слов само по себе не подтверждает дубль.",
        "",
    ]
    for item in matches:
        i,j,l,h = (item[key] for key in ("first","stop","later","later_stop"))
        output.extend([
            f'[{i}:{j}) {tc(item["start_ms"])} | {item["early_text"]}',
            f'  Позже [{l}:{h}) {tc(item["later_ms"])} | {item["late_text"]}',
            f'  Контекст раньше: {item["before"]} [возможный вырез] {item["after"]}',
        ])
        if item["alternatives"]:
            output.append("  Другие поздние места: " + ", ".join(
                f'[{hit["later"]}:{hit["later_stop"]}) {tc(hit["later_ms"])}'
                for hit in item["alternatives"]))
        output.append("")
    output.extend(["Похожие формулировки с различиями. Это диапазоны для разбора, а не границы вырезов.", ""])
    for item in similar:
        i,j,l,h = (item[key] for key in ("first","stop","later","later_stop"))
        output.extend([
            f'[{i}:{j}) {tc(item["start_ms"])} | {item["early_text"]}',
            f'  Позже [{l}:{h}) {tc(item["later_ms"])} | {item["late_text"]}',
            "  Проверить: " + "; ".join(flag["text"] for flag in item["semantic_flags"]),
            "",
        ])
    path.write_text("\n".join(output), encoding="utf-8-sig")
    return matches,similar
