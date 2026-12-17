"""Review full sentences in localized replay passages, preserving uncovered claims."""
from bisect import bisect_left
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from functools import lru_cache

from autodd import message, stem
from cut_checks import semantic_flags, tokens
from replay_detail_trial import conflicting_substitution, details_without_support, loses_negative_instruction
from replay_fragments import add_fragments, safe_join
from replay_nli_trial import infer


def sentence_spans(words, first, stop):
    start = first
    for i in range(first, stop):
        if not words[i].data["text"].rstrip().endswith((".", "!", "?", "…")):
            continue
        while start < i and not tokens(words[start]):
            start += 1
        if start < i and words[start].data["text"].lstrip()[:1].isupper():
            yield start, i + 1
        start = i + 1


def nearby_alignment(words, early, late, neighbors, starts):
    a, b = early
    c, d = late
    at = bisect_left(starts, words[a].start - 10000)
    for i in range(at, len(starts)):
        if starts[i] > words[b - 1].end + 10000:
            break
        item = neighbors[i]
        p, q = item["first"], item["stop"]
        if p < b and a < q:
            continue
        if words[p].speaker != words[a].speaker:
            continue
        support = item["support"]
        x, y = support["later"], support["later_stop"]
        if not (x <= c <= y or abs(words[x].start - words[c].start) <= 10000):
            continue
        # The two pieces must keep their order and have comparable offsets.
        if (p < a and x > c) or (p > a and y <= c):
            continue
        if abs((words[c].start - words[a].start) - (words[x].start - words[p].start)) <= 9000:
            return True
    return False


def recover_sentence_claims(words, pack, edges, decisions, model):
    by_case = defaultdict(list)
    for item in decisions:
        if item["support"]:
            i = bisect_left(edges, item["first"] + 1)
            by_case[i].append(item)
    requests = []
    for case in pack["cases"]:
        number = case["case"]
        right = case["stop"]
        spans = list(sentence_spans(words, case["first"], right))
        starts = [a for a, _ in spans]
        term_lists = [tuple(t for w in words[a:b] for t in tokens(w)) for a, b in spans]
        lexicons = [Counter(stem(t) for t in sequence if len(t) >= 4) for sequence in term_lists]
        neighbors = by_case[number]
        neighbor_starts = [words[x["first"]].start for x in neighbors]
        rank = defaultdict(dict)
        for candidate in case["candidates"]:
            if candidate["score"] < .60:
                continue
            a, b = candidate["early_range"]
            c, d = candidate["late_range"]
            for i in range(max(0, bisect_left(starts, a) - 1), bisect_left(starts, b)):
                lo, hi = spans[i]
                if not (6 <= len(term_lists[i]) <= 36 and lexicons[i] and a < hi <= d):
                    continue
                if any(x["first"] < hi and lo < x["stop"] for x in neighbors):
                    continue
                if not safe_join(words, lo, hi, right):
                    continue
                if words[hi - 1].data["text"].rstrip().endswith("?"):
                    continue
                for j in range(max(i + 1, bisect_left(starts, c) - 1), bisect_left(starts, d)):
                    x, y = spans[j]
                    if not (hi <= x and c < y and 5 <= len(term_lists[j]) <= 45):
                        continue
                    if words[lo].speaker != words[x].speaker:
                        continue
                    if any(w.speaker != words[lo].speaker for w in words[lo:hi] if w.text):
                        continue
                    if any(w.speaker != words[x].speaker for w in words[x:y] if w.text):
                        continue
                    common = lexicons[i] & lexicons[j]
                    agreement = sum(common.values()) / sum(lexicons[i].values())
                    if len(common) < 3 or agreement < .62:
                        continue
                    ordered = SequenceMatcher(None, term_lists[i], term_lists[j], autojunk=False)
                    gap = words[x].start - words[hi - 1].end
                    direct = hi + 3 >= x and gap <= 1400 and ordered.ratio() >= .80
                    if not direct and not nearby_alignment(words, (lo, hi), (x, y), neighbors, neighbor_starts):
                        continue
                    if (details_without_support(words, lo, hi, x, y)
                            or conflicting_substitution(words, lo, hi, x, y)
                            or loses_negative_instruction(words, lo, hi, x, y)):
                        continue
                    if any(f["kind"] in {"polarity", "condition", "number", "limit"}
                           for f in semantic_flags(words, lo, hi, x, y)):
                        continue
                    rank[i][j] = agreement + .2 * ordered.ratio()
        for i, targets in rank.items():
            for j, _ in sorted(targets.items(), key=lambda p: p[1], reverse=True)[:3]:
                a, b = spans[i]
                c, d = spans[j]
                requests.append((a, b, c, d))
    inputs = [(message(words, c, d), message(words, a, b)) for a, b, c, d in requests]
    proposals = []
    for (a, b, c, d), score in zip(requests, infer(model, inputs)):
        if score < .88:
            continue
        proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                              end_ms=words[b - 1].end, kind="retake",
                              support=dict(later=c, later_stop=d, issues=0, score=score,
                                           method="sentence_claim")))
    return proposals, len(requests)


def recover_questions_in_scene_replays(words, scenes, edges, model):
    """Recover a rephrased question only when the long replay corroborates its continuation."""
    requests = []

    def tape(a, b):
        return [(stem(t), w.speaker) for w in words[a:b] for t in tokens(w)]

    for scene in scenes:
        case_end = edges[scene["case"]]
        links = scene["links"]
        for before, current, after in zip(links, links[1:], links[2:]):
            a, b = current["early_words"]
            c, d = current["late_words"]
            while b > a and not words[b - 1].text:
                b -= 1
            while d > c and not words[d - 1].text:
                d -= 1
            if not (before["early_words"][1] <= a < b <= after["early_words"][0]
                    and before["late_words"][1] <= c < d <= after["late_words"][0]):
                continue
            if not (words[b - 1].data["text"].rstrip().endswith("?")
                    and words[d - 1].data["text"].rstrip().endswith("?") and safe_join(words, a, b, case_end)):
                continue
            early, late = tape(a, b), tape(c, d)
            if not 6 <= len(early) <= 24 or not 6 <= len(late) <= 24:
                continue
            if len({s for _, s in early}) != 1 or len({s for _, s in late}) != 1:
                continue
            same_question = SequenceMatcher(None, [t for t, _ in early], [t for t, _ in late], autojunk=False)
            if same_question.ratio() < .65 or details_without_support(words, a, b, c, d):
                continue
            early_next, late_next = tape(b, min(case_end, b + 15)), tape(d, min(case_end, d + 15))
            left = [t for t, _ in early_next]
            right = [t for t, _ in late_next]
            follow = SequenceMatcher(None, left, right, autojunk=False).find_longest_match()
            if (max(follow.a, follow.b) > 2 or len(set(left[follow.a:follow.a + follow.size])) < 4
                    or any(s != early[0][1] for _, s in early_next[follow.a:follow.a + follow.size])
                    or any(s != late[0][1] for _, s in late_next[follow.b:follow.b + follow.size])):
                continue
            requests.append((a, b, c, d))
    if not requests:
        return []
    pairs = [(message(words, a, b), message(words, c, d)) for a, b, c, d in requests]
    scores = iter(infer(model, [pair for left, right in pairs for pair in ((right, left), (left, right))]))
    return [dict(first=a, stop=b, start_ms=words[a].start, end_ms=words[b - 1].end, kind="retake",
                 support=dict(later=c, later_stop=d, issues=0, score=min(forward, reverse), verified_exchange=True))
            for (a, b, c, d), (forward, reverse) in zip(requests, zip(scores, scores))
            if min(forward, reverse) >= .90]


def prefer_corroborated_question_replays(reviewed, questions):
    """Keep conflicting weaker cuts in the timeline when their broad support blocks a clear retake."""
    added = restored = 0
    for candidate in sorted(questions, key=lambda x: x["support"]["later"], reverse=True):
        a, b = candidate["first"], candidate["stop"]
        blockers = [item for item in reviewed if item["stop"] <= a and item["support"]
                    and item["support"]["later"] < b and item["support"]["later_stop"] > a]
        retained_ms = sum(item["end_ms"] - item["start_ms"] for item in blockers)
        if retained_ms >= candidate["end_ms"] - candidate["start_ms"]:
            continue
        remaining = [item for item in reviewed if item not in blockers]
        updated, count = add_fragments(remaining, [candidate])
        if count:
            reviewed = updated
            added += count
            restored += len(blockers)
    return reviewed, added, restored

def recover_claims_before_replay(words, pack, decisions, model):
    """Compare complete claims immediately preceding a corroborated repeated passage."""
    @lru_cache(maxsize=8192)
    def terms(a, b):
        return tuple(stem(t) for w in words[a:b] for t in tokens(w))

    requests = {}
    basis = {item["first"]: item for item in decisions if item["support"]}
    removed = {i for item in decisions for i in range(item["first"], item["stop"])}
    for case in pack["cases"]:
        lower, upper = case["first"], case["stop"]
        spans = list(sentence_spans(words, lower, upper))
        starts = [a for a, _ in spans]
        for a, b in spans:
            item = basis.get(b)
            if item is None or removed.intersection(range(a, b)):
                continue
            speaker = words[a].speaker
            if (words[b].speaker != speaker or any(w.text and w.speaker != speaker for w in words[a:b])
                    or not words[b - 1].data["text"].rstrip().endswith((".", "!"))
                    or not safe_join(words, a, b, upper)):
                continue
            support = item["support"]
            x, y = support["later"], support["later_stop"]
            if words[x].start - words[b].start > 37000:
                continue
            before = {t for t in terms(a, b) if len(t) >= 3}
            neighbor = terms(b, item["stop"])
            if not 3 <= len(before) <= 23 or len(neighbor) < 5:
                continue
            for i in range(bisect_left(starts, item["stop"]), bisect_left(starts, y)):
                c, d = spans[i]
                if not x <= d < y or d + 6 > upper:
                    continue
                if words[d].speaker != speaker or any(w.text and w.speaker != speaker for w in words[c:d]):
                    continue
                if not words[d - 1].data["text"].rstrip().endswith((".", "!")):
                    continue
                if words[d].start - words[d - 1].end > 1600:
                    continue
                # Start of the following repeated passage, within its wider support window.
                following = terms(d, min(y, d + 9))
                aligned = SequenceMatcher(None, neighbor[:6], following[:7], autojunk=False)
                first = aligned.find_longest_match()
                if first.a != 0 or first.b != 0 or first.size < 3:
                    continue
                after = terms(c, d)
                common = before.intersection(after)
                if len(common) < 3 or len(common) * 2 < len(before) or len(after) > 40:
                    continue
                scope = words, a, b, c, d
                if (details_without_support(*scope) or conflicting_substitution(*scope)
                        or loses_negative_instruction(*scope)):
                    continue
                if any(flag["kind"] in {"polarity", "condition", "number", "limit"}
                       for flag in semantic_flags(*scope)):
                    continue
                requests[a, b, c, d] = (message(words, c, d), message(words, a, b))
    proposals = []
    for (a, b, c, d), score in zip(requests, infer(model, list(requests.values()))):
        if score >= .95:
            proposals.append(dict(first=a, stop=b, start_ms=words[a].start,
                                  end_ms=words[b - 1].end, kind="retake",
                                  support=dict(later=c, later_stop=d, issues=0,
                                               score=score, method="claim_before_replay")))
    return proposals, len(requests)

def add_linked_claims(words, decisions, proposals):
    """Add an independently matched claim when earlier proofs can be bounded safely."""
    from replay_fragments import add_fragments

    def shorten(item, before):
        support = item["support"]
        left = [token for word in words[item["first"]:item["stop"]] for token in tokens(word)]
        if len(left) < 4:
            return None
        speaker = words[item["first"]].speaker
        if any(w.text and w.speaker != speaker for w in words[item["first"]:item["stop"]]):
            return None
        for a, b in sentence_spans(words, support["later"], before):
            if any(w.text and w.speaker != speaker for w in words[a:b]):
                continue
            right = [token for word in words[a:b] for token in tokens(word)]
            if right[:len(left)] != left or not any(len(token) >= 5 for token in right):
                continue
            return dict(item, support=dict(support, later_stop=b))
        return None

    added = 0
    for proposal in sorted(proposals, key=lambda x: x["support"]["later"], reverse=True):
        a = proposal["first"]
        revised = []
        for item in decisions:
            support = item["support"]
            if support and support["later"] < a < support["later_stop"]:
                tighter = shorten(item, a)
                if tighter is not None:
                    item = tighter
            revised.append(item)
        decisions_with_claim, count = add_fragments(revised, [proposal])
        if count:
            decisions = decisions_with_claim
            added += count
    return decisions, added
