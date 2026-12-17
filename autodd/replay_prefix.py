"""Find unfinished earlier attempts covered by a later montage block opening."""

from bisect import bisect_left
from collections import defaultdict

from autodd import turn_starts
from cut_checks import tokens
from replay_fragments import PREPOSITIONS


LEADS = (("ну", "что", "ж"), ("ну", "что", "же"), ("ну",), ("э",), ("эм",))
LATE_INSERTIONS = {"ну", "э", "эм", "даже"}
UNFINISHED = {"и", "а", "но", "что", "чтобы", "если", "как", "потому"}


def without_lead(tape):
    terms = tuple(term for term, _ in tape)
    for lead in LEADS:
        if terms[:len(lead)] == lead:
            return tape[len(lead):]
    return tape


def opening_coverage(early, later):
    """Return the offset of the next spoken token after the covered prefix."""
    j = skipped = 0
    for token, _ in early:
        while j < len(later) and token != later[j][0] and later[j][0] in LATE_INSERTIONS and skipped < 2:
            j += 1
            skipped += 1
        if j == len(later) or token != later[j][0]:
            return None
        j += 1
    return j if j < len(later) else None


def recover_ordered_openings(words, cases):
    proposals = []
    for case in cases:
        low, high = case["first"], case["stop"]
        anchor_set = set(case["block_starts"])
        anchors = sorted(anchor_set)
        if not anchors:
            continue
        boundaries = sorted(set(turn_starts(words, low, high)) | anchor_set | {high})
        tape = [(term, i) for i in range(low, high) for term in tokens(words[i])]
        word_indices = [i for _, i in tape]
        attempts = defaultdict(list)
        for a, end in zip(boundaries, boundaries[1:]):
            for start in range(a, end):
                previous = words[start - 1] if start > low else None
                if start != a and (previous is None or not previous.data["text"].rstrip().endswith((",", ":", ";"))):
                    continue
                if previous is not None and previous.text in PREPOSITIONS:
                    continue
                left, right = bisect_left(word_indices, start), bisect_left(word_indices, end)
                early = without_lead(tape[left:right])
                if not 4 <= len(early) <= 23 or early[-1][0] not in UNFINISHED:
                    continue
                if len({term for term, _ in early if len(term) >= 4}) < 2:
                    continue
                a1, b1 = word_indices[left], word_indices[right - 1] + 1
                if words[b1 - 1].data["text"].rstrip().endswith(("?", "!")):
                    continue
                attempts[tuple(term for term, _ in early[:3])].append((a1, b1, early, a in anchor_set and start == a))

        for seam in reversed(anchors):
            offset = bisect_left(word_indices, seam)
            stop = min(len(tape), offset + 35)
            future = without_lead(tape[offset:stop])
            if len(future) < 5:
                continue
            c = future[0][1]
            speaker = words[c].speaker
            if words[c].start - words[seam].start > 1800:
                continue
            head = tuple(term for term, _ in future[:3])
            for a, b, early, anchored in reversed(attempts.get(head, ())):
                if b > seam or not 0 <= words[c].start - words[b - 1].end <= 12000:
                    continue
                j = opening_coverage(early, future)
                if j is None:
                    continue
                last, following = future[j - 1][1], future[j][1]
                content = next((i for term, i in future[j:j + 5] if len(term) >= 4 and term not in UNFINISHED), None)
                if (words[last].data["text"].rstrip().endswith((".", "?", "!"))
                        or words[following].start - words[last].end > 1400
                        or content is None or any(w.text and w.speaker != speaker for w in words[a:content + 1])):
                    continue
                between = tape[bisect_left(word_indices, b):offset]
                adjacent = not between and words[c].start - words[b - 1].end <= 2300
                # A third take at a real cut can corroborate an otherwise distant restart.
                # Any words between attempts stay outside the proposed removal.
                k = bisect_left(anchors, b)
                if not adjacent and anchored and k < len(anchors) and anchors[k] < seam and len(between) <= 9:
                    middle = bisect_left(word_indices, anchors[k])
                    middle_head = tuple(term for term, _ in tape[middle:middle + 3])
                    adjacent = middle_head == head
                if not adjacent:
                    continue
                proposals.append(dict(first=a, stop=b, start_ms=words[a].start, end_ms=words[b - 1].end,
                                      kind="retake", support=dict(later=c, later_stop=content + 1, issues=0,
                                                                  score=1.0, restart_corroborated=True,
                                                                  method="ordered_block_opening")))
    return proposals
