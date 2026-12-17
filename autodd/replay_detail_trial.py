"""Private probe for rejecting unverified factual details in a proposed cut."""
import re

from autodd import message, stem
from cut_checks import semantic_flags, tokens, unmatched_speech
from exchange_trial import fact_conflicts
from replay_quantities import measured_amount_conflict, quantity_conflict

QUALIFIERS = re.compile(
    r"\b(?:для|чтобы|ради|из-за|потому что|вместо|если|кроме|до|после|через|"
    r"при условии|как минимум|не раньше|в течение|больше чем|меньше чем)\b"
)
LOCATIVE = re.compile(r"\b(?:в|на|из|возле|около|у)\s+(?:этом|этой|этих|том|той|том же)\b")


def details_without_support(words,first,stop,later,later_stop):
    early=message(words,first,stop)
    late=message(words,later,later_stop)
    findings=[]
    if quantity_conflict(early,late) or measured_amount_conflict(early,late):
        findings.append(dict(kind="quantity_difference",first=first,stop=stop,text=early))
    for label in (x for x in fact_conflicts(early,late) if x!="number_difference"):
        findings.append(dict(kind=label,first=first,stop=stop,text=early))
    for value in semantic_flags(words,first,stop,later,later_stop):
        if value["kind"]=="comparison":
            findings.append(value)
    late_roots={stem(t) for w in words[later:later_stop] for t in tokens(w)}
    for gap in unmatched_speech(words,first,stop,later,later_stop):
        a,b=gap["first"],gap["stop"]
        text=message(words,max(first,a-1),b)
        lowered=text.lower().replace("ё","е")
        if QUALIFIERS.search(lowered) or LOCATIVE.search(lowered):
            findings.append(dict(kind="unmatched_qualifier",first=a,stop=b,text=text,
                                 unmatched_roots=sorted({stem(term) for term in gap["terms"]})))
        for i in range(a,b):
            if i==first or words[i-1].text not in {"в","на","из","для","у","с"}:
                continue
            raw=words[i].data["text"].lstrip()
            if raw[:1].isupper() and any(len(t)>=4 and stem(t) not in late_roots for t in tokens(words[i])):
                findings.append(dict(kind="unmatched_name",first=i-1,stop=i+1,text=message(words,i-1,i+1),
                                     unmatched_roots=sorted({stem(t) for t in tokens(words[i]) if stem(t) not in late_roots})))
    for i in range(first + 1, stop):
        raw = words[i].data["text"].strip()
        previous = words[i - 1].data["text"].rstrip()
        if not raw or not raw[0].isupper() or not previous or previous.endswith((".", "!", "?", "…")):
            continue
        missing = {stem(token) for token in tokens(words[i]) if len(token) >= 4} - late_roots
        if missing:
            findings.append(dict(kind="unmatched_interior_name", first=i, stop=i + 1,
                                 text=message(words, i, i + 1), unmatched_roots=sorted(missing)))
    return findings + role_or_condition_changes(words,first,stop,later,later_stop)

def conflicting_substitution(words,first,stop,later,later_stop):
    """Report a changed content term inside otherwise close wording."""
    from difflib import SequenceMatcher

    def indexed(a,b):
        return [(stem(t),i) for i in range(a,b) for t in tokens(words[i])]

    left,right=indexed(first,stop),indexed(later,later_stop)
    if min(len(left),len(right))<6:
        return []
    x,y=[t for t,_ in left],[t for t,_ in right]
    alignment=SequenceMatcher(None,x,y,autojunk=False)
    edits=alignment.get_opcodes()
    findings=[]
    for position,(tag,a,b,c,d) in enumerate(edits):
        if tag!="replace" or b-a!=1 or d-c!=1 or position==0 or position==len(edits)-1:
            continue
        if min(len(x[a]),len(y[c]))<4:
            continue
        prev,nxt=edits[position-1],edits[position+1]
        if prev[0]!="equal" or nxt[0]!="equal" or min(prev[2]-prev[1],nxt[2]-nxt[1])<2:
            continue
        if SequenceMatcher(None,x[a],y[c],autojunk=False).ratio()>=.58:
            continue
        i,j=left[a][1],right[c][1]
        findings.append(dict(kind="changed_content_word",first=i,stop=i+1,
                             later=j,later_stop=j+1,text=message(words,max(first,i-2),min(stop,i+3)),
                             replacement=message(words,max(later,j-2),min(later_stop,j+3))))
    return findings

SELF_POSSESSIVE=re.compile(r"сво(?:й|я|е|и|его|ей|их|ему|им|ю|ем|ими)")
THIRD_POSSESSIVE={"его","ее","их"}
SECOND_POSSESSIVE=re.compile(r"тво(?:й|я|е|и|его|ей|их|ему|им|ю|ем|ими)")


def role_or_condition_changes(words,first,stop,later,later_stop, *, second_person_only=False):
    def indexed(a,b):
        return [(token,i) for i in range(a,b) for token in tokens(words[i])]

    left,right=indexed(first,stop),indexed(later,later_stop)
    findings=[]
    for mode,side,other in (("self_to_third",left,right),("third_to_self",right,left)):
        for k,(token,i) in enumerate(side):
            if not SELF_POSSESSIVE.fullmatch(token):
                continue
            subject={stem(t) for t,_ in side[k+1:k+4] if len(t)>=4}
            if not subject:
                continue
            for j,(term,y) in enumerate(other):
                if not SECOND_POSSESSIVE.fullmatch(term) and (second_person_only or term not in THIRD_POSSESSIVE):
                    continue
                context={stem(t) for t,_ in other[j+1:j+4] if len(t)>=4}
                if subject & context:
                    findings.append(dict(kind=mode,first=first,stop=stop,
                                         text=message(words,first,stop),
                                         replacement=message(words,later,later_stop)))
                    break
    if not second_person_only and left and left[0][0]=="если" and right and right[0][0]=="если":
        common={stem(t) for t,_ in right[:12]}
        end=next((k+1 for k,(_,i) in enumerate(left)
                  if words[i].data["text"].rstrip().endswith((",",".","?","!"))),len(left))
        conditional=left[:end]
        if len(conditional)<=10 and any(len(token)>=5 and stem(token) not in common
                                         for token,_ in conditional):
            findings.append(dict(kind="conditional_change",first=first,stop=stop,
                                 text=message(words,first,stop),
                                 replacement=message(words,later,later_stop)))
    return findings



def loses_negative_instruction(words, first, stop, later, later_stop):
    def instructions(a, b):
        terms = [term for word in words[a:b] for term in tokens(word)]
        return {following for term, following in zip(terms, terms[1:])
                if term == "не" and len(following) >= 6 and following.endswith(("йте", "ьте"))}

    earlier = instructions(first, stop)
    return bool(earlier - instructions(later, later_stop))


def changes_statement_polarity(words, first, stop, later, later_stop):
    """Detect an inserted or omitted 'не' before a corresponding predicate."""
    def predicates(a, b):
        clause = []
        for word in words[a:b]:
            for term in tokens(word):
                negated = bool(clause and clause[-1] == "не")
                context = clause[:-1] if negated else clause
                if len(context) >= 3 and len(term) >= 4:
                    yield tuple(context[-3:]), stem(term), negated
                clause.append(term)
            if word.data["text"].rstrip().endswith((".", "!", "?", "…")):
                clause.clear()

    late = list(predicates(later, later_stop))
    for context, action, negated in predicates(first, stop):
        variants = {polarity for prefix, root, polarity in late if prefix == context
                    and (root == action or (len(root) >= 5 and len(action) >= 5 and root[:5] == action[:5]))}
        if variants == {not negated}:
            return True
    return False


def lacks_matching_question_continuation(words, first, stop, later, later_stop, case_end=None):
    """Treat a distant repeated question as a new exchange until its continuation agrees."""
    from difflib import SequenceMatcher
    from autodd import signature
    from scene_review import CUES

    if words[later].start - words[first].start < 45000:
        return False
    if not words[stop - 1].data["text"].rstrip().endswith("?"):
        return False
    question = signature(words, first, stop)
    if not question:
        return True
    limit = len(words) if case_end is None else case_end
    early_context = message(words, stop, min(limit, later, stop + 20)).lower().replace("ё", "е")
    if first and CUES.search(early_context):
        speaker = words[first].speaker
        for anchor in range(max(1, later), min(later_stop, later + 12)):
            if words[anchor].speaker != speaker or words[anchor - 1].speaker == speaker:
                continue
            if words[anchor - 1].speaker != words[first - 1].speaker:
                continue
            previous = signature(words, max(0, first - 8), first)
            repeated = signature(words, max(0, anchor - 8), anchor)
            if len(previous) < 4 or previous[-4:] != repeated[-4:]:
                continue
            edge = anchor + 1
            while edge < later_stop and words[edge].speaker == speaker:
                edge += 1
            if SequenceMatcher(None, question, signature(words, anchor, edge), autojunk=False).ratio() >= .80:
                return False
    late_end = None
    for i in range(later, later_stop):
        if not words[i].data["text"].rstrip().endswith("?"):
            continue
        counterpart = signature(words, later, i + 1)
        if SequenceMatcher(None, question, counterpart, autojunk=False).ratio() >= .65:
            late_end = i + 1
            break
    if late_end is None:
        return True

    def following(start):
        if start >= limit:
            return ()
        end = start
        while end < limit and end < start + 24 and words[end].start - words[start].start <= 6500:
            end += 1
        return signature(words, start, end)

    earlier, newer = following(stop), following(late_end)
    matching = SequenceMatcher(None, earlier, newer, autojunk=False).get_matching_blocks()
    covered = sum(block.size for block in matching)
    return covered < 3 or covered < .55 * len(earlier)





def loses_question_subject(words, first, stop, later, later_stop):
    """Preserve a question when a reply intervenes and its subject becomes a statement."""
    from autodd import signature

    if not words[stop - 1].data["text"].rstrip().endswith("?"):
        return False
    if words[later].start - words[first].start >= 45000:
        return False
    subject = {stem for stem in signature(words, first, stop) if len(stem) >= 5}
    if not subject or stop >= later:
        return False
    speaker = words[stop - 1].speaker
    interruptions = [i for i in range(stop, later) if words[i].text and words[i].speaker != speaker]
    if len(interruptions) < 4:
        return False
    start = later
    for end in range(later, later_stop):
        text = words[end].data["text"].rstrip()
        if text.endswith("?") and subject <= set(signature(words, start, end + 1)):
            return False
        if text.endswith((".", "!", "?", "…")):
            start = end + 1
    return subject <= set(signature(words, later, later_stop))


def lacks_matching_terminal_detail(words, first, stop, later, later_stop):
    """Keep short assertions when a terminal location or object is replaced."""
    from difflib import SequenceMatcher
    from autodd import signature, stem

    old = [token for word in words[first:stop] for token in tokens(word)]
    new = [token for word in words[later:later_stop] for token in tokens(word)]
    if not (4 <= len(old) <= 8 and len(new) >= len(old)):
        return False
    if old[-2] not in {"в", "на", "из", "у", "под", "возле"} or len(old[-1]) < 4:
        return False
    if stem(old[-1]) in signature(words, later, later_stop):
        return False
    prefix = [stem(token) for token in old[:-1]]
    for i, token in enumerate(new[:-1]):
        if token != old[-2]:
            continue
        aligned = [stem(t) for t in new[max(0, i - len(prefix) + 1):i + 1]]
        if SequenceMatcher(None, prefix, aligned, autojunk=False).ratio() >= .80:
            return True
    return False



def loses_opening_proposal(words, first, stop, later, later_stop):
    """Preserve an opening proposal when the later turn starts at its consequence."""
    from autodd import signature

    early = [token for word in words[first:stop] for token in tokens(word)]
    if not early or early[0] not in {"давай", "давайте"}:
        return False
    if len(early) < 7 or early[3] != "и" or early[4] != "потом":
        return False
    details = {stem(token) for token in early[1:3] if len(token) >= 5}
    if not details:
        return False
    later_terms = signature(words, later, later_stop)
    return not details <= set(later_terms)


def question_precedes_standalone_answer(words, first, stop, later, later_stop):
    """Preserve the lead-in to a standalone negative answer."""
    if stop >= later or later - stop > 12:
        return False
    tail = next((w.data["text"].rstrip() for w in reversed(words[first:stop]) if w.text), "")
    if not tail.endswith("?"):
        return False
    return any(w.data["text"].strip().lower() in {"нет.", "нет!", "нет…"}
               for w in words[stop:later])


def missing_complete_statement(words, first, stop, later, later_stop):
    """Retain a separate substantive statement embedded in a larger repeat."""
    from autodd import signature

    late = set(signature(words, later, later_stop))
    start = first
    for end in range(first, stop):
        if not words[end].data["text"].rstrip().endswith((".", "!")):
            continue
        if start > first:
            roots = signature(words, start, end + 1)
            content = {root for root in roots if len(root) >= 4}
            if len(roots) >= 3 and len(content) >= 2 and not content.intersection(late):
                return True
        start = end + 1
    return False


PATRONYMIC = re.compile(r"[а-я]+(?:овна|евна|ична|ович|евич|ичу|ичем)$")


def changed_formal_address(words, first, stop, later, later_stop):
    def names(a, b):
        terms = [(token, w.data["text"].lstrip()[:1].isupper())
                 for w in words[a:b] for token in tokens(w)]
        return {(name, patronymic) for (name, cap), (patronymic, next_cap) in zip(terms, terms[1:])
                if cap and next_cap and len(name) >= 3 and PATRONYMIC.fullmatch(patronymic)}

    early = names(first, stop)
    late = names(later, later_stop)
    return bool(early and late and early.isdisjoint(late))


def missing_explicit_limit(words, first, stop, later, later_stop):
    def terms(a, b):
        return [token for w in words[a:b] for token in tokens(w)]

    before, after = terms(first, stop), terms(later, later_stop)
    qualifiers = {"слишком", "чрезмерно"}
    return bool(qualifiers.intersection(before) and not qualifiers.intersection(after))


QUALIFIED_NUMBER = re.compile(
    r"(?:(?P<modifier>почти|примерно|около|ориентировочно|приблизительно)\s+)?"
    r"(?P<number>\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)"
)


def number_qualification_changed(words, first, stop, later, later_stop):
    def numbers(a, b):
        text = message(words, a, b).casefold()
        return {(int(re.sub(r"\s", "", m["number"])), m["modifier"] or "exact")
                for m in QUALIFIED_NUMBER.finditer(text)}

    early, late = numbers(first, stop), numbers(later, later_stop)
    return any((number, mode) not in late and any(n == number for n, _ in late)
               for number, mode in early)


def different_invited_action(words, first, stop, later, later_stop):
    def actions(a, b):
        sequence = [token for word in words[a:b] for token in tokens(word)]
        return {stem(action) for cue, action in zip(sequence, sequence[1:])
                if cue in {"давай", "давайте"} and len(action) >= 5}

    early, late = actions(first, stop), actions(later, later_stop)
    return bool(early and late and early.isdisjoint(late))


def replaced_by_direct_negative_answer(words, first, stop, later, later_stop):
    if later != stop:
        return False
    tail = next((w.data["text"].rstrip() for w in reversed(words[first:stop]) if w.text), "")
    spoken = next((w.data["text"].lstrip().lower() for w in words[later:later_stop] if w.text), "")
    return tail.endswith("?") and spoken.startswith(("нет,", "нет.", "нет!"))


DEMONSTRATIVE_MODIFIERS = {"такой", "такая", "такое", "такие", "такого", "такому",
                          "таким", "таких", "такую", "таком", "такою"}


def loses_question_characterization(words, first, stop, later, later_stop):
    """Preserve an explicit characterization omitted from a repeated question."""
    tail = next((w.data["text"].rstrip() for w in reversed(words[first:stop]) if w.text), "")
    if not tail.endswith("?"):
        return False
    early = [token for word in words[first:stop] for token in tokens(word)]
    late = {stem(token) for word in words[later:later_stop] for token in tokens(word)}
    return any(modifier in DEMONSTRATIVE_MODIFIERS and len(detail) >= 5 and stem(detail) not in late
               for modifier, detail in zip(early, early[1:]))


def replaces_personal_refusal_with_recap(words, first, stop, later, later_stop):
    """Preserve a speaker's first-person refusal across a recap by someone else."""
    early = [token for word in words[first:stop] for token in tokens(word)]
    if len(early) < 4 or early[:3] != ["я", "не", "хочу"]:
        return False
    speaker = words[first].speaker
    relevant = {stem(token) for token in early[3:] if len(token) >= 5}
    if not relevant:
        return False
    return relevant.isdisjoint(stem(token) for word in words[later:later_stop]
                               if word.speaker == speaker for token in tokens(word))


def lacks_distant_exchange(words, first, stop, later, later_stop, case_start, case_end):
    """Require corroboration outside the repeated wording for distant retakes."""
    from difflib import SequenceMatcher
    from scene_review import CUES

    if words[later].start - words[first].start < 45_000:
        return False

    def indexed(a, b):
        return [(stem(t), words[i].speaker, i) for i in range(a, b)
                for t in tokens(words[i]) if len(t) >= 4]

    # Locate the actual late occurrence inside a broad candidate window.
    early = indexed(first, stop)
    late = indexed(later, later_stop)
    if not early or not late:
        return True
    anchor = SequenceMatcher(None, [t for t, _, _ in early],
                            [t for t, _, _ in late], autojunk=False).find_longest_match()
    if anchor.size < 2:
        return True
    late_first = late[anchor.b][2]
    late_end = late[anchor.b + anchor.size - 1][2] + 1
    lead = min(18, first - case_start, late_first - case_start)
    tail = min(18, case_end - stop, case_end - late_end)
    contexts = ((first - lead, first, late_first - lead, late_first),
                (stop, stop + tail, late_end, late_end + tail))
    for a, b, c, d in contexts:
        x, y = indexed(a, b), indexed(c, d)
        edges = SequenceMatcher(None, [(t, s) for t, s, _ in x],
                                 [(t, s) for t, s, _ in y], autojunk=False).get_matching_blocks()
        for block in edges:
            terms = {t for t, _, _ in x[block.a:block.a + block.size]}
            if len(terms) >= 4:
                return False
    # A recorded instruction to restart can corroborate an otherwise isolated line.
    cue = message(words, stop, min(later, stop + 16)).lower().replace("ё", "е")
    return not (anchor.size == len(early) and len(early) >= 4 and CUES.search(cue))



def loses_qualified_negation(words, first, stop, later, later_stop):
    def phrase(a, b):
        return [token for word in words[a:b] for token in tokens(word)]

    early = phrase(first, stop)
    late = phrase(later, later_stop)
    qualifiers = {"почти", "практически", "фактически"}
    early_qualified = {stem(action) for q, n, action in zip(early, early[1:], early[2:])
                       if q in qualifiers and n == "не"}
    late_qualified = {stem(action) for q, n, action in zip(late, late[1:], late[2:])
                      if q in qualifiers and n == "не"}
    return bool(early_qualified - late_qualified)


def loses_discussion_topic(words, first, stop, later, later_stop):
    def topics(a, b):
        terms = [t for w in words[a:b] for t in tokens(w)]
        return {stem(terms[i + 1]) for i in range(1, len(terms) - 1)
                if terms[i] == "к" and len(terms[i + 1]) >= 5
                and any(t.startswith(("вернем", "вернут", "возвращ")) for t in terms[max(0, i - 4):i])}

    early = topics(first, stop)
    late = topics(later, later_stop)
    return bool(early - late)


SHORT_RESPONSES = {("да", "нет"), ("ну", "нет"), ("да", "да")}


def only_response_formula_matches(words, first, stop, later, later_stop):
    """Treat a habitual reply opening as insufficient evidence of the same answer."""
    def terms(a, b):
        return [token for word in words[a:b] for token in tokens(word)]

    early = terms(first, stop)
    late = terms(later, later_stop)
    for i in range(min(2, len(early) - 1)):
        opening = tuple(early[i:i + 2])
        if opening not in SHORT_RESPONSES:
            continue
        remainder = early[i + 2:]
        claims = {stem(token) for token in remainder if len(token) >= 5}
        if len(remainder) < 3 or not claims:
            continue
        matches = [j for j in range(len(late) - 1) if tuple(late[j:j + 2]) == opening]
        if matches and all(claims.isdisjoint(stem(token) for token in late[j + 2:j + 2 + len(remainder) + 3])
                           for j in matches):
            return True
    return False

def loses_coordinated_item(words, first, stop, later, later_stop):
    """Keep a distinct opening item coordinated with material the later take retains."""
    indexed = [(t, w) for w in words[first:stop] for t in tokens(w)]
    early = [t for t, _ in indexed]
    late = [stem(t) for w in words[later:later_stop] for t in tokens(w)]
    for index in range(1, min(4, len(early) - 3)):
        if early[index] != "и" or any(len(token) < 4 for token in early[:index]):
            continue
        if any(w.data["text"].rstrip().endswith((",", ":", ".", "!", "?", "…")) for _, w in indexed[:index]):
            continue
        omitted = {stem(token) for token in early[:index]}
        continuation = [stem(token) for token in early[index + 1:index + 4]]
        if (omitted.isdisjoint(late)
                and any(late[offset:offset + 3] == continuation for offset in range(len(late) - 2))):
            return True
    return False


def loses_full_name(words, first, stop, later, later_stop):
    """Preserve the association of surname, first name and patronymic."""
    def names(a, b):
        terms = [(token, w) for w in words[a:b] for token in tokens(w)]
        return {tuple(stem(token) for token, _ in triple)
                for triple in zip(terms, terms[1:], terms[2:])
                if all(w.data["text"].lstrip()[:1].isupper() and len(token) >= 3 for token, w in triple)
                and all(not w.data["text"].rstrip().endswith((",", ":", ".", "!", "?", "…"))
                        for _, w in triple[:2])
                and len({w.speaker for _, w in triple}) == 1
                and PATRONYMIC.fullmatch(triple[-1][0])}

    return bool(names(first, stop) - names(later, later_stop))


def loses_emphasized_reference(words, first, stop, later, later_stop):
    """Send omitted uppercase references to review when the rest is repeated."""
    late = {stem(token) for word in words[later:later_stop] for token in tokens(word)}
    for word in words[first:stop]:
        raw = word.data["text"].strip(" \t.,:;!?…«»\"")
        if re.fullmatch(r"[А-ЯЁ]{3,}", raw) and stem(raw.lower().replace("ё", "е")) not in late:
            return True
    return False


def changes_opening_frequency(words, first, stop, later, later_stop):
    """Check a frequency word just outside either matched clause boundary."""
    frequency = {"редко", "иногда", "часто", "регулярно", "обычно", "всегда", "никогда", "постоянно"}

    def opening(a, b):
        head = next((i for i in range(a, b) if words[i].text), None)
        if head is None:
            return (), None
        terms = [token for word in words[head:b] for token in tokens(word)]
        if terms and terms[0] in frequency:
            return tuple(terms[1:3]), terms[0]
        if head:
            previous = words[head - 1]
            if (previous.text in frequency and previous.speaker == words[head].speaker
                    and not previous.data["text"].rstrip().endswith((".", "?", "!", ",", ":", ";", "…"))
                    and words[head].start - previous.end <= 900):
                return tuple(terms[:2]), previous.text
        return tuple(terms[:2]), None

    early, early_frequency = opening(first, stop)
    late, late_frequency = opening(later, later_stop)
    return len(early) == 2 and early == late and early_frequency != late_frequency


def loses_helping_role(words, first, stop, later, later_stop):
    """Distinguish helping someone do an action from doing it oneself."""
    early = [t for w in words[first:stop] for t in tokens(w)]
    late = [t for w in words[later:later_stop] for t in tokens(w)]
    help_prefix = ("помог", "помоч")
    if any(token.startswith(help_prefix) for token in late):
        return False
    roots = {stem(token) for token in late}
    return any(token.startswith(help_prefix)
               and any(len(action) >= 5 and action.endswith(("ть", "ться")) and stem(action) in roots
                       for action in early[i + 1:i + 6])
               for i, token in enumerate(early))


def changes_pronominal_participant(words, first, stop, later, later_stop):
    """Flag a change of person inside an otherwise matching statement."""
    from difflib import SequenceMatcher

    early = [t for w in words[first:stop] for t in tokens(w)]
    late = [t for w in words[later:later_stop] for t in tokens(w)]
    third = {"его", "ее", "ему", "ей", "их", "им"}
    second = {"тебя", "тебе", "вас", "вам"}
    for tag, a, b, c, d in SequenceMatcher(None, early, late, autojunk=False).get_opcodes():
        if tag != "replace" or b - a != 1 or d - c != 1 or min(a, c) < 2:
            continue
        if early[a - 2:a] != late[c - 2:c] or early[b:b + 2] != late[d:d + 2] or len(early[b:b + 2]) != 2:
            continue
        x, y = early[a], late[c]
        if (x in third and y in second) or (x in second and y in third):
            return True
    return False


PROPOSED_SPAN = (
    r"\bна ((?:\d+|один|одну|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|несколько)"
    r" (?:день|дня|дней|недел[а-я]+|месяц[а-я]*|год[а-я]*|лет))\b"
)


def proposal_becomes_refusal(words, first, stop, later, later_stop):
    """Keep the original proposal when the later line declines the same duration."""
    earlier = " ".join(t for word in words[first:stop] for t in tokens(word))
    after = " ".join(t for word in words[later:later_stop] for t in tokens(word))
    offers = re.findall(PROPOSED_SPAN + r" (?:это )?будет\b", earlier)
    if not offers:
        return False
    kept = set(re.findall(PROPOSED_SPAN + r" (?:это )?будет\b", after))
    refusals = set(re.findall(PROPOSED_SPAN + r"(?: [а-я]+){0,3} не соглас[а-я]+\b", after))
    return bool((set(offers) & refusals) - kept)

def changes_family_relationship(words, first, stop, later, later_stop):
    def relations(a, b):
        terms = [term for word in words[a:b] for term in tokens(word)]
        kinship = {"сын", "доч", "мат", "отец", "брат", "сестр", "внук", "внучк", "мам", "пап"}
        return {(stem(noun), owner) for owner, noun in zip(terms, terms[1:])
                if owner in {"мой", "моя", "мои", "твой", "твоя", "твои", "ваш", "ваша", "ваши"}
                and stem(noun) in kinship}

    early = relations(first, stop)
    late = relations(later, later_stop)
    return any((noun, owner) not in late and any(n == noun for n, _ in late) for noun, owner in early)


def replaces_collective_subject(words, first, stop, later, later_stop):
    early = [term for word in words[first:stop] for term in tokens(word)]
    late = [term for word in words[later:later_stop] for term in tokens(word)]
    if not 4 <= len(early) <= 12 or early[0] != "все":
        return False
    tail = early[1:4]
    matching_subjects = {late[i - 1] for i in range(1, len(late) - 2) if late[i:i + 3] == tail}
    return "все" not in matching_subjects and bool(matching_subjects & {"ты", "вы", "он", "она", "я"})


def lacks_followup_for_stock_reply(words, first, stop, later, later_stop):
    from scene_review import CUES

    line = [term for word in words[first:stop] for term in tokens(word)]
    if not 3 <= len(line) <= 6 or "уже" not in line:
        return False
    if not any(term.startswith(("объясня", "объясни", "сказа", "говори", "рассказыва")) for term in line):
        return False
    if any(len(term) >= 5 and not term.startswith(("объясня", "объясни", "сказа", "говори", "рассказыва"))
           for term in line):
        return False
    if later - stop < 9 or words[later].start - words[stop - 1].end < 6000:
        return False
    if CUES.search(message(words, stop, later).lower().replace("ё", "е")):
        return False
    future = [term for word in words[later:later_stop] for term in tokens(word)]
    continuation = [stem(term) for word in words[stop:min(later, stop + 12)] for term in tokens(word)
                    if len(term) >= 4]
    if len(set(continuation)) < 2:
        return False
    for i in range(len(future) - len(line) + 1):
        if future[i:i + len(line)] == line:
            following = {stem(term) for term in future[i + len(line):i + len(line) + 12] if len(term) >= 4}
            if len(following.intersection(continuation)) >= 2:
                return False
    return True
