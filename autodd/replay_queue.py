"""Build a right-to-left queue of earlier attempts from one transcript."""
from bisect import bisect_right
from collections import defaultdict

from autodd import message, turn_starts


def replay_queue(words, first, stop, cuts, pairs, edits):
    speech = turn_starts(words, first, stop)
    starts = sorted(set(speech) | set(cuts))
    cut_set = set(cuts)
    removed = {i for edit in edits for i in range(edit["first"], edit["stop"])}
    redirects = {i: (edit["later"],edit["later_stop"])
                 for edit in edits if edit.get("kind","retake") == "retake"
                 for i in range(edit["first"],edit["stop"])}
    queue = defaultdict(dict)
    for pair in pairs:
        left, right = pair["early"], pair["late"]
        redirected = redirects.get(right)
        if pair["score"] < .52 or (right in removed and redirected is None):
            continue
        target = redirected[0] if redirected is not None else right
        pos = bisect_right(starts, target) - 1
        anchor = starts[pos]
        if target - anchor > 12:
            anchor = target
        # The candidate can start inside a previous turn. Clip its review window
        # at the later anchor and keep the original start for local inspection.
        a, b = pair["early_range"]
        b = min(b, right)
        if a >= b:
            continue
        if not any(i not in removed and words[i].text for i in range(a,b)):
            continue
        occupied = queue[anchor]
        early_turn = speech[bisect_right(speech, left) - 1]
        previous = occupied.get(early_turn)
        if previous is not None and previous["score"] >= pair["score"]:
            continue
        spans = []
        for i in range(a,b):
            if i in removed:
                continue
            if spans and i == spans[-1][1]:
                spans[-1][1] += 1
            else:
                spans.append([i,i+1])
        spans = [[x,y] for x,y in spans if message(words,x,y)]
        occupied[early_turn] = dict(early=left, later=right, early_range=[a,b],
                                    later_range=pair["late_range"], retained_support=redirected, score=pair["score"],
                                    remaining=spans, partial=any(i in removed for i in range(a,b)))
    return [
        dict(anchor=anchor, is_cut=anchor in cut_set,
             attempts=sorted(attempts.values(),key=lambda item:item["early"],reverse=True))
        for anchor,attempts in sorted(queue.items(),reverse=True)
    ]


def write_replay_queue(folder, case, words, first, stop, cuts, pairs, edits, tc):
    queue = replay_queue(words, first, stop, cuts, pairs, edits)
    lines = [
        f"Дело {case}. Поздние опоры справа налево.",
        "Для каждой опоры доведите просмотр всех ранних попыток до решения.",
        "Окна дают контекст. Сверяйте порядок реплик и не принимайте окно за готовый вырез.",
        "",
    ]

    def render(a,b):
        return f"[{a}:{b}) {tc(words[a].start)} | {message(words,a,b)}"

    if edits:
        # Give each remaining early passage one representative in the follow-up.
        # Long windows alone are weak evidence. Prefer strong or nearby matches.
        ranked = []
        for group in queue:
            for item in group["attempts"]:
                first_word = item["early"]
                later_word = item["later"]
                near = words[later_word].start - words[first_word].start <= 45000
                if item["score"] < (.58 if near else .68):
                    continue
                speech = sum(words[i].end-words[i].start for a,b in item["remaining"]
                             for i in range(a,b) if words[i].text)
                if speech >= 850:
                    priority = item["score"] * min(speech,8000) * (1.25 if near else 1)
                    ranked.append((priority,speech,item))
        occupied = set()
        followup = []
        for _,speech,item in sorted(ranked,key=lambda row:(row[0],row[2]["later"]),reverse=True):
            left,right = item["early_range"]
            area = set(range(left,right))
            if len(occupied & area)*2 > len(area):
                continue
            occupied.update(area)
            followup.append((speech,item))
        lines.extend(["Оставшиеся ранние фрагменты для повторной сверки.",
                      "Сначала проверьте сильные совпадения. Окно может включать уникальную речь.", ""])
        for speech,item in followup[:24]:
            lines.append(f'  В окне осталось {speech/1000:.2f} с распознанной речи.')
            lines.extend("  Раньше " + render(a,b) for a,b in item["remaining"])
            lines.append("  Позже  " + render(*(item["retained_support"] or item["later_range"])))
            lines.append("")
    for group in queue:
        anchor = group["anchor"]
        basis = "монтажный стык" if group["is_cut"] else "речевая опора"
        lines.append(f'{tc(words[anchor].start)} [{anchor}] {basis}')
        for item in group["attempts"]:
            state = "часть окна уже удалена" if item["partial"] else "окно ещё в записи"
            lines.append(f'  {item["score"]:.2f} {state}')
            lines.append("    Раньше " + render(*item["early_range"]))
            lines.append("    Позже  " + render(*item["later_range"]))
            if item["retained_support"] is not None:
                lines.append("    Этот промежуточный заход уже вырезан. Сверить с оставленным "+
                             render(*item["retained_support"]))
            if item["partial"]:
                lines.append("    Проверить оставшееся:")
                lines.extend("      " + render(a,b) for a,b in item["remaining"])
        lines.append("")
    (folder / f"case-{case:02d}-queue.txt").write_text("\n".join(lines),encoding="utf-8-sig")
    return queue
