"""Retrieve earlier attempts of real block openings with a local multilingual E5 model."""

from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

import numpy as np

from autodd import message, stem, turn_starts
from cut_checks import semantic_flags, tokens
from replay_detail_trial import conflicting_substitution, details_without_support
from replay_fragments import safe_join
from replay_nli_trial import infer

MODEL = "model_qint8_avx512_vnni.onnx"
TOKENIZER = "tokenizer.json"
NUMBER_WORDS = re.compile(
    r"\b(?:[0-9]+|ноль|нуль|один|одна|одно|дв[ае]|три|четыре|пять|шесть|семь|восемь|девять|"
    r"десять|[а-я]+надцать|двадцать|тридцать|сорок|[а-я]+десят|сто|двести|триста|четыреста|"
    r"[а-я]+сот|тысяч[аиу]?|миллион[а-я]*)\b"
)
FAREWELL = re.compile(r"\b(?:прощаюсь|до свидания|всего доброго|всего хорошего)\b", re.I)


class E5Encoder:
    def __init__(self, directory):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        self.session = ort.InferenceSession(str(directory / MODEL), sess_options=options,
                                           providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(directory / TOKENIZER))
        self.tokenizer.enable_truncation(max_length=128)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")

    def encode(self, texts):
        batches = []
        for i in range(0, len(texts), 48):
            batch = self.tokenizer.encode_batch(["query: " + text for text in texts[i:i + 48]])
            inputs = {name: np.asarray([getattr(item, attr) for item in batch], dtype=np.int64)
                      for name, attr in (("input_ids", "ids"), ("attention_mask", "attention_mask"),
                                         ("token_type_ids", "type_ids"))}
            states = self.session.run(["last_hidden_state"], inputs)[0]
            mask = inputs["attention_mask"][..., None].astype(np.float32)
            pooled = (states * mask).sum(axis=1) / mask.sum(axis=1)
            batches.append(pooled / np.linalg.norm(pooled, axis=1, keepdims=True))
        return np.concatenate(batches, axis=0)


@dataclass(frozen=True)
class Passage:
    first: int
    stop: int
    text: str
    block: bool


def passages(words, case):
    lower, upper = case["first"], case["stop"]
    anchors = set(case["block_starts"])
    boundaries = sorted(set(turn_starts(words, lower, upper)) | anchors | {upper})
    result = []
    for a, b in zip(boundaries, boundaries[1:]):
        spoken = [i for i in range(a, b) if words[i].text]
        if not 4 <= len(spoken) <= 35:
            continue
        start, stop = spoken[0], spoken[-1] + 1
        result.append(Passage(start, stop, message(words, start, stop), a in anchors))
    return result


def locate_candidates(words, cases, encoder, chosen):
    removed = {i for edit in chosen for i in range(edit["first"], edit["stop"])}
    for case in cases:
        if not case["block_starts"]:
            continue
        spans = passages(words, case)
        queries = [i for i, span in enumerate(spans) if span.block]
        if not queries:
            continue
        vectors = encoder.encode([span.text for span in spans])
        for i in reversed(queries):
            target = spans[i]
            if removed.intersection(range(target.first, target.stop)):
                continue
            scores = vectors[:i] @ vectors[i]
            taken = 0
            for j in np.argsort(-scores, kind="stable"):
                if scores[j] < .83 or taken == 3:
                    break
                earlier = spans[j]
                if removed.intersection(range(earlier.first, earlier.stop)):
                    continue
                if words[target.first].start - words[earlier.stop - 1].end < 1500:
                    continue
                taken += 1
                yield case, earlier, target, float(scores[j])


def normalized_terms(words, a, b):
    return [stem(token) for word in words[a:b] for token in tokens(word)]


def corroborates(words, case, early, late):
    a, b, c, d = early.first, early.stop, late.first, late.stop
    if not (words[b - 1].data["text"].rstrip().endswith((".", "?", "!"))
            and words[d - 1].data["text"].rstrip().endswith((".", "?", "!"))):
        return False
    if words[b - 1].data["text"].rstrip().endswith("?") != words[d - 1].data["text"].rstrip().endswith("?"):
        return False
    if not safe_join(words, a, b, case["stop"]):
        return False
    if NUMBER_WORDS.findall(early.text.lower()) != NUMBER_WORDS.findall(late.text.lower()):
        return False
    left = normalized_terms(words, a, b)
    right = normalized_terms(words, c, d)
    # E5 proposes paraphrases. Require some concrete shared words before checking context.
    shared = Counter(t for t in left if len(t) >= 4) & Counter(right)
    if len(shared) < 2:
        return False
    following_early = normalized_terms(words, b, min(c, b + 22))
    following_late = normalized_terms(words, d, min(case["stop"], d + 22))
    match = SequenceMatcher(None, following_early, following_late, autojunk=False).find_longest_match()
    repeated = following_early[match.a:match.a + match.size]
    distinctive = len({t for t in repeated if len(t) >= 4})
    same_speaker = words[a].speaker == words[c].speaker
    seconds_apart = (words[c].start - words[b - 1].end) / 1000
    close_restart = same_speaker and seconds_apart <= 25 and match.size >= 5 and distinctive >= 2
    matching_continuation = max(match.a, match.b) <= 4 and (distinctive >= 3 or close_restart)
    early_farewells = set(FAREWELL.findall(message(words, b, min(c, b + 32)).lower()))
    late_farewells = set(FAREWELL.findall(message(words, d, min(case["stop"], d + 32)).lower()))
    same_farewell = (same_speaker and seconds_apart <= 75 and not early.text.endswith("?")
                     and bool(early_farewells & late_farewells))
    if not (matching_continuation or same_farewell):
        return False
    if SequenceMatcher(None, left, right, autojunk=False).ratio() < (.40 if same_farewell else .48):
        return False
    if (details_without_support(words, a, b, c, d) or conflicting_substitution(words, a, b, c, d)
            or any(flag["kind"] in {"polarity", "condition", "number", "limit"}
                   for flag in semantic_flags(words, a, b, c, d))):
        return False
    return True


def build_e5_review(words, cases, chosen, directory, nli):
    review, pending, proposals = [], [], []
    if not any(case["block_starts"] for case in cases):
        return review, proposals
    for case, early, late, score in locate_candidates(words, cases, E5Encoder(directory), chosen):
        row = dict(case=case["case"], first=early.first, stop=early.stop, later=late.first, later_stop=late.stop,
                   start_ms=words[early.first].start, end_ms=words[early.stop - 1].end,
                   later_start_ms=words[late.first].start, earlier_text=early.text, later_text=late.text,
                   e5_similarity=round(score, 4), evidence="retrieval_only")
        review.append(row)
        if nli and corroborates(words, case, early, late):
            pending.append(row)
            row["evidence"] = "matching_continuation"
    if not pending:
        return review, proposals
    pairs = [pair for r in pending for pair in ((r["later_text"], r["earlier_text"]), (r["earlier_text"], r["later_text"]))]
    scores = iter(infer(nli, pairs))
    for row, (forward, reverse) in zip(pending, zip(scores, scores)):
        row["mutual_entailment"] = round(min(forward, reverse), 4)
        if min(forward, reverse) < .90:
            continue
        row["evidence"] = "mutual_entailment_and_continuation"
        proposals.append(dict(first=row["first"], stop=row["stop"], start_ms=row["start_ms"], end_ms=row["end_ms"],
                              kind="retake", support=dict(later=row["later"], later_stop=row["later_stop"],
                                                         issues=0, score=min(forward, reverse), verified_exchange=True)))
    return review, proposals
