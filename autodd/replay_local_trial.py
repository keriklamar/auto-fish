"""Find short same-speaker retakes with ordered lexical anchors and semantic checks."""
from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache

from autodd import message, signature
from cut_checks import semantic_flags, tokens
from replay_detail_trial import conflicting_substitution, details_without_support, loses_negative_instruction
from replay_fragments import safe_join
from replay_nli_trial import infer


@lru_cache(maxsize=16384)
def close_root(left, right):
    if left == right:
        return True
    return (min(len(left), len(right)) >= 5 and left[:4] == right[:4]
            and SequenceMatcher(None, left, right, autojunk=False).ratio() >= .88)


def ordered_coverage(early, later):
    """Match substantive stems in order while tolerating a one-letter inflection."""
    table = [0] * (len(later) + 1)
    for left in early:
        above_left = table[0]
        for j, right in enumerate(later, 1):
            above = table[j]
            table[j] = max(table[j - 1], above, above_left + close_root(left, right))
            above_left = above
    return table[-1]


def changes_singular_person(words, first, stop, later, later_stop):
    people = {"я": "я", "буду": "я", "ты": "ты", "будешь": "ты"}
    old = {people[token] for word in words[first:stop] for token in tokens(word) if token in people}
    new = {people[token] for word in words[later:later_stop] for token in tokens(word) if token in people}
    return len(old) == len(new) == 1 and old != new


def local_start(words, index, lower):
    """Use a phrase boundary, including an abandoned relative opening when evident."""
    if index == lower:
        return index
    if words[index - 1].data["text"].rstrip().endswith((".", "!", "?", "…", ",", ":")):
        return index
    if index - 2 <= lower or words[index].start - words[index - 1].end < 1200:
        return None
    if words[index - 2].text not in {"который", "которая", "которые", "которых", "куда", "где"}:
        return None
    if words[index - 1].text not in {"я", "мы", "ты", "вы", "он", "она", "они"}:
        return None
    if words[index - 3].data["text"].rstrip().endswith(",") and words[index - 2].speaker == words[index].speaker:
        return index - 2
    return None


def recover_local_paraphrases(words, rows, edges, decisions, model):
    by_case = defaultdict(list)
    for row in rows:
        by_case[row["case"]].append(row)
    current = {i for edit in decisions for i in range(edit["first"], edit["stop"])}
    held = {i for edit in decisions if edit["support"]
            for i in range(edit["support"]["later"], edit["support"]["later_stop"])}

    @lru_cache(maxsize=8192)
    def terms(a, b):
        return tuple(stem for stem in signature(words, a, b) if len(stem) >= 4)

    requests = []
    for case, units in by_case.items():
        right = edges[case]
        for i in range(len(units) - 2, -1, -1):
            row = units[i]
            a, b = row["first"], row["stop"]
            first = local_start(words, a, edges[case - 1])
            if first is None:
                continue
            if current.intersection(range(first, b)) or held.intersection(range(first, b)):
                continue
            left = terms(a, b)
            if not (4 <= len(left) <= 23 and safe_join(words, a, b, right)):
                continue
            if len(set(left)) < 3 or words[b - 1].data["text"].rstrip().endswith("?"):
                continue
            speaker = words[a].speaker
            if any(w.speaker != speaker for w in words[a:b] if w.text):
                continue
            candidates = []
            for j in range(i + 1, min(i + 9, len(units))):
                c = units[j]["first"]
                gap = words[c].start - words[b - 1].end
                if gap > 22000:
                    break
                if words[c].speaker != speaker or (j > i + 1 and not row["local"][3] >= .32):
                    continue
                intervening = signature(words, b, c)
                if (j > i + 1 and not (set(intervening) & set(signature(words, a, b)))
                        and any(w.speaker != speaker for w in words[b:c] if w.text)):
                    continue
                for unit in units[j:min(len(units), j + 2)]:
                    d = unit["stop"]
                    new = terms(c, d)
                    if len(new) < 3 or len(new) > min(26, len(left) * 2 + 5):
                        continue
                    if any(w.speaker != speaker for w in words[c:d] if w.text):
                        continue
                    longest = ordered_coverage(left, new)
                    if longest < 3 or longest / len(left) < .64:
                        continue
                    if not any(close_root(x, y) for x in left[:2] for y in new[:2]):
                        continue
                    if details_without_support(words, a, b, c, d) or conflicting_substitution(words, a, b, c, d):
                        continue
                    if loses_negative_instruction(words, a, b, c, d) or changes_singular_person(words, a, b, c, d):
                        continue
                    if any(f["kind"] in {"polarity", "condition", "number", "limit"}
                           for f in semantic_flags(words, a, b, c, d)):
                        continue
                    score = longest / len(left) - .08 * (j > i + 1)
                    candidates.append((score, c, d))
            for _, c, d in sorted(candidates, reverse=True)[:3]:
                requests.append((first, a, b, c, d))
    batch = [(message(words, c, d), message(words, a, b)) for _, a, b, c, d in requests]
    chosen = []
    for (first, a, b, c, d), prob in zip(requests, infer(model, batch)):
        if prob >= .90:
            chosen.append(dict(first=first, stop=b, start_ms=words[first].start,
                               end_ms=words[b - 1].end, kind="retake",
                               support=dict(later=c, later_stop=d, score=prob, issues=0,
                                            method="local_paraphrase")))
    return chosen, len(requests)



def extend_literal_clause_tails(words, rows, edges, decisions):
    """Expand a confirmed exact replay across a matching next complete clause."""
    import re
    from bisect import bisect_right

    from replay_fragments import add_fragments
    from scene_review import CUES

    units = {row["first"]: row["stop"] for row in rows}
    result = decisions

    def raw(a, b):
        return [(token, i) for i in range(a, b) for token in tokens(words[i])]

    count = 0
    for old in reversed(decisions):
        if not old["support"]:
            continue
        a, b = old["first"], old["stop"]
        c = old["support"]["later"]
        end = units.get(b)
        right = edges[bisect_right(edges, a)]
        if (end is None or end > c or end >= right
                or words[c].start - words[a].start > 26000
                or words[b].start - words[b - 1].end > 2500):
            continue
        tail = raw(b, end)
        base = raw(a, b)
        if len(base) < 4 or not 2 <= len(tail) <= 8 or len({t for t, _ in tail if len(t) >= 4}) < 2:
            continue
        if not words[end - 1].data["text"].rstrip().endswith((".", "!")):
            continue
        if end < c:
            between = message(words, end, c).lower().replace("ё", "е")
            if not (CUES.search(between) or re.search(r"своими словами (?:сказать|рассказать)", between)):
                continue
        if not safe_join(words, a, end, right):
            continue
        before = base + tail
        after = raw(c, min(right, c + len(before) + 6))[:len(before)]
        if [t for t, _ in before] != [t for t, _ in after]:
            continue
        speaker = words[a].speaker
        if any(words[i].speaker != speaker for _, i in before + after):
            continue
        support = {**old["support"], "later_stop": max(old["support"]["later_stop"], after[-1][1] + 1)}
        update = dict(old, stop=end, end_ms=words[end - 1].end, support=support)
        revised, accepted = add_fragments([x for x in result if x is not old], [update])
        if accepted:
            result = revised
            count += 1
    return result, count
