"""Build a trial RUBA from a single transcript and fixed numeric model parameters."""
import argparse
from bisect import bisect_right
import json
from pathlib import Path

import numpy as np

from autodd import apply_review, cut_word_indices, digest, find_edits, message, output_ruba, read_geometry, read_transcript
from replay_detail_trial import (changed_formal_address, changes_family_relationship, changes_opening_frequency,
                                 changes_statement_polarity,
                                 changes_pronominal_participant, replaces_collective_subject,
                                 loses_coordinated_item, loses_emphasized_reference, loses_full_name, loses_helping_role,
                                 missing_complete_statement, missing_explicit_limit, proposal_becomes_refusal,
                                 lacks_matching_question_continuation, lacks_matching_terminal_detail,
                                 lacks_followup_for_stock_reply,
                                 loses_negative_instruction, loses_opening_proposal, loses_question_subject,
                                 question_precedes_standalone_answer, role_or_condition_changes,
                                 different_invited_action, number_qualification_changed,
                                 replaced_by_direct_negative_answer, loses_question_characterization,
                                 replaces_personal_refusal_with_recap, lacks_distant_exchange,
                                 loses_qualified_negation, loses_discussion_topic, only_response_formula_matches)
from replay_fragments import (add_fragments, extend_exact_block_openings, fragment_candidates,
                              recover_anchored_chain_openings,
                              recover_between_literal_supports,
                              recover_contiguous_attempts, recover_exact_units, recover_interrupted_prefixes,
                              recover_interrupted_statements,
                              recover_linked_units, recover_literal_exchanges, recover_repeated_introductions,
                              recover_replays_after_confirmed_exchange, recover_short_lines_before_restart,
                              recover_short_rehearsed_starts, recover_literal_scene_statements,
                              recover_resumed_statements, safe_join)
from replay_inference import gap_features, select, support_options, units_and_features
from replay_prefix import recover_ordered_openings
from review_pack import audit_ranges, candidate_pairs, word_features, write_case
from scene_review import long_scene_candidates


def predict(rows, forest):
    if not rows:
        return []
    x=np.asarray([row["features"] for row in rows],dtype=np.float32)
    if x.shape[1]!=forest["feature_count"]:
        raise ValueError("Forest feature schema does not match the extractor.")
    predictions=np.zeros(len(rows),dtype=float)
    for left,right,feature,threshold,value in forest["trees"]:
        l,r,f,t,v=map(np.asarray,(left,right,feature,threshold,value))
        node=np.zeros(len(rows),dtype=int)
        pending=np.arange(len(rows))
        for _ in range(len(f)):
            active=pending[f[node[pending]]>=0]
            if not len(active):
                break
            u=node[active]
            node[active]=np.where(x[active,f[u]]<=t[u],l[u],r[u])
            pending=active
        else:
            raise ValueError("Invalid tree: traversal did not finish.")
        predictions+=v[node]
    return (predictions/len(forest["trees"])).tolist()


def pack_for(words, edges, prior, destination, cuts=()):
    anchored = cut_word_indices(words, cuts)
    features=list(word_features(words,(6,12,18,30)))
    cases=[]
    for case,(a,b) in enumerate(zip(edges,edges[1:]),1):
        starts = sorted(i for i in anchored if a <= i < b)
        hits=candidate_pairs(words,a,b,starts,features,prior)
        cases.append(dict(case=case,first=a,stop=b,block_starts=starts,
                          candidates=write_case(destination,words,case,a,b,starts,hits)))
    return {"cases":cases}


def compile_plan(words, edges, source_hash, chosen, gaps):
    plan=dict(input_sha256=source_hash,edits=[],technical=[],technical_gaps=[])
    for item in chosen:
        a,b=item["first"],item["stop"]
        base=dict(first=a,stop=b,start_ms=item["start_ms"],end_ms=item["end_ms"])
        if item["kind"]=="retake":
            support=item["support"]
            reason = ("Interrupted attempt fully covered by a later block opening."
                      if support.get("method") == "ordered_block_opening"
                      else "Near-verbatim ordered replay in retained speech.")
            base.update(later=support["later"],later_stop=support["later_stop"],
                        reason=reason)
            plan["edits"].append(base)
        else:
            base["reason"]="Isolated production cue."
            plan["technical"].append(base)
    # Only bridge two confirmed adjacent attempts. Any other pause needs review.
    joins={(x["end_ms"],y["start_ms"]):x["stop"]-1
           for x,y in zip(chosen,chosen[1:]) if x["stop"]==y["first"] and y["first"] not in edges}
    for item in gaps:
        a,b=item["start_ms"],item["end_ms"]
        if item["prob"]>=.55 and 0<b-a<=10000 and (a,b) in joins:
            plan["technical_gaps"].append(dict(after=joins[(a,b)],start_ms=a,end_ms=b,
                                               reason="Pause between two independently supported cuts."))
    return plan


def save(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


def review_decisions(words, chosen, edges):
    reviewed = []
    rejected = []
    for item in chosen:
        support = item.get("support")
        reason = None
        if item["kind"] == "retake" and support:
            scope = (words, item["first"], item["stop"], support["later"], support["later_stop"])
            case = bisect_right(edges, item["first"])
            if loses_negative_instruction(*scope):
                reason = "Negative instruction absent from the retained passage."
            elif changes_statement_polarity(*scope):
                reason = "The matching statement changes between affirmative and negative wording."
            elif role_or_condition_changes(*scope, second_person_only=True):
                reason = "The later wording assigns the detail to another person."
            elif loses_opening_proposal(*scope):
                reason = "The later passage starts after a distinct proposal."
            elif question_precedes_standalone_answer(*scope):
                reason = "The question introduces a standalone negative answer."
            elif changed_formal_address(*scope):
                reason = "The later wording addresses another person."
            elif loses_full_name(*scope):
                reason = "The later wording does not preserve the person's full name."
            elif loses_emphasized_reference(*scope):
                reason = "The later wording omits a word transcribed in capitals. Check the named reference."
            elif changes_opening_frequency(*scope):
                reason = "The later clause changes the frequency of the claim."
            elif changes_pronominal_participant(*scope):
                reason = "The later wording changes the participant referred to."
            elif changes_family_relationship(*scope):
                reason = "The later wording attributes the family relationship to another participant."
            elif replaces_collective_subject(*scope):
                reason = "The later wording changes a collective statement into an individual accusation."
            elif lacks_followup_for_stock_reply(*scope):
                reason = "A repeated reply formula has a different continuation."
            elif loses_helping_role(*scope):
                reason = "The later wording omits the distinction between helping and doing."
            elif loses_coordinated_item(*scope):
                reason = "The later wording omits a separate item in a coordinated statement."
            elif proposal_becomes_refusal(*scope):
                reason = "A refusal of the proposed duration does not preserve the proposal."
            elif missing_complete_statement(*scope) or missing_explicit_limit(*scope):
                reason = "The later passage omits a specific statement or qualifier."
            elif different_invited_action(*scope):
                reason = "The later wording asks for a different action."
            elif replaced_by_direct_negative_answer(*scope):
                reason = "The late passage answers the early question."
            elif number_qualification_changed(*scope):
                reason = "The later wording changes whether the quantity is exact."
            elif loses_question_characterization(*scope):
                reason = "The later question omits a specific characterization."
            elif replaces_personal_refusal_with_recap(*scope):
                reason = "Another person's recap does not replace the first-person refusal."
            elif loses_qualified_negation(*scope):
                reason = "The later wording removes a qualifier on a negative statement."
            elif loses_discussion_topic(*scope):
                reason = "The later invitation omits a specific discussion topic."
            elif only_response_formula_matches(*scope):
                reason = "The later reply repeats the response formula but omits the early claim."
            elif loses_question_subject(*scope):
                reason = "A repeated subject does not preserve the interrupted question."
            elif lacks_matching_terminal_detail(*scope):
                reason = "Specific terminal detail differs from the later passage."
            elif not support.get("verified_exchange") and lacks_matching_question_continuation(*scope, case_end=edges[case]):
                reason = "Distant question without corroborating dialogue continuation."
            elif not (support.get("verified_exchange") or support.get("restart_corroborated")
                      or support.get("verified_scene_replay")) and lacks_distant_exchange(*scope, edges[case - 1], edges[case]):
                reason = "Isolated distant similarity without a matching exchange."
        if reason:
            first, stop = item["first"], item["stop"]
            later, later_stop = support["later"], support["later_stop"]
            rejected.append({
                "case": case, "first": first, "stop": stop,
                "start_ms": item["start_ms"], "end_ms": item["end_ms"],
                "earlier_text": message(words, first, stop),
                "later": later, "later_stop": later_stop,
                "later_start_ms": words[later].start, "later_end_ms": words[later_stop - 1].end,
                "later_text": message(words, later, later_stop),
                "reason": reason,
            })
        else:
            reviewed.append(item)
    return reviewed, rejected


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("input",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--model",type=Path,required=True)
    parser.add_argument("--nli",type=Path)
    parser.add_argument("--sentence-claims", action="store_true")
    parser.add_argument("--local-paraphrases", action="store_true")
    parser.add_argument("--e5", type=Path, help="Directory with local multilingual E5 ONNX weights and tokenizer.")
    parser.add_argument("--e5-apply", action="store_true", help="Include E5 proposals that pass all replay checks.")
    opt=parser.parse_args()
    if (opt.sentence_claims or opt.local_paraphrases) and not opt.nli:
        parser.error("Semantic experiments require a local --nli model")
    if opt.e5_apply and not (opt.e5 and opt.nli):
        parser.error("Applying E5 proposals requires local --e5 and --nli models.")
    payload,words=read_transcript(opt.input)
    source_hash=digest(opt.input)
    model=json.loads(opt.model.read_text(encoding="utf-8-sig"))
    if model["schema"]!=1:
        raise ValueError("Unknown schema.")
    generated=[opt.output/f for f in ("RUBA.json","edits.json","plan.json","audit.json")]
    if {p.resolve() for p in generated} & {opt.input.resolve(),opt.model.resolve()}:
        raise ValueError("Output would overwrite an input.")
    opt.output.mkdir(parents=True,exist_ok=True)
    scratch=opt.output/"Cases"
    scratch.mkdir(exist_ok=True)
    cuts, case_edges = read_geometry(None, source_hash, words, payload)
    accepted, review, edges=find_edits(words,cuts,case_edges)
    pack=pack_for(words,edges,accepted+review,scratch,cuts)
    rows=units_and_features(words,pack)
    for row,p in zip(rows,predict(rows,model["speech"])):
        row["prob"]=p
    gaps=gap_features(rows)
    for row,p in zip(gaps,predict(gaps,model["gap"])):
        row["prob"]=p
    groups=support_options(words,rows,pack)
    if opt.nli:
        from replay_nli_trial import recover_entailments
        print("NLI pairs / passed:",*recover_entailments(words,rows,pack,opt.nli),flush=True)
    chosen=[item for case,group in groups.items() for item in select(
        [row for row in group if safe_join(words,row["first"],row["stop"],edges[case])],.50,1)]
    chosen,fragment_count=add_fragments(chosen,fragment_candidates(words,rows,pack,edges))
    chosen,recovered_count=add_fragments(chosen,recover_exact_units(words,rows,pack,edges))
    chosen,linked_count=add_fragments(chosen,recover_linked_units(words,groups,chosen,edges))
    chosen, contiguous_count = recover_contiguous_attempts(words, rows, edges, chosen)
    if opt.sentence_claims:
        from replay_sentence_trial import recover_sentence_claims, recover_claims_before_replay, add_linked_claims
        sentence_proposals, considered = recover_sentence_claims(words, pack, edges, chosen, opt.nli)
        chosen, accepted_sentences = add_fragments(chosen, sentence_proposals)
        print("Sentence pairs / passed / selected:", considered, len(sentence_proposals), accepted_sentences, flush=True)
    if opt.local_paraphrases:
        from replay_local_trial import extend_literal_clause_tails, recover_local_paraphrases
        local_proposals, considered = recover_local_paraphrases(words, rows, edges, chosen, opt.nli)
        chosen, accepted_local = add_fragments(chosen, local_proposals)
        chosen, tails = extend_literal_clause_tails(words, rows, edges, chosen)
        print("Local pairs / passed / selected:", considered, len(local_proposals), accepted_local, "literal tails:", tails, flush=True)
    chosen, exchanges = add_fragments(chosen, recover_literal_exchanges(words, groups, pack, edges))
    print("Cuts corroborated by a repeated dialogue:", exchanges, flush=True)
    chosen, prefixes = add_fragments(chosen, recover_interrupted_prefixes(words, groups, pack, edges))
    print("Interrupted prefixes:", prefixes, flush=True)
    chosen, introductions = add_fragments(chosen, recover_repeated_introductions(words, groups, pack, edges))
    print("Repeated introductions within a case:", introductions, flush=True)
    chosen, openings = extend_exact_block_openings(words, pack["cases"], edges, chosen)
    print("Confirmed block openings extended:", openings, flush=True)
    reviewed, rejected = review_decisions(words, chosen, edges)
    if opt.sentence_claims:
        preceding, considered = recover_claims_before_replay(words, pack, reviewed, opt.nli)
        linked, accepted = add_linked_claims(words, reviewed, preceding)
        if accepted:
            checked, conflicts = review_decisions(words, linked, edges)
            if conflicts:
                accepted = 0
            else:
                reviewed = checked
        print("Claims before repeated passage / considered / selected:", considered, accepted, flush=True)
    deferred = [entry for entry in rejected
                if entry["reason"] == "Isolated distant similarity without a matching exchange."]
    alternatives = recover_replays_after_confirmed_exchange(words, reviewed, deferred, edges)
    alternatives.extend(recover_short_lines_before_restart(words, reviewed, deferred))
    alternatives.extend(recover_short_rehearsed_starts(words, deferred))
    alternatives.extend(recover_anchored_chain_openings(words, pack["cases"], reviewed))
    alternatives.extend(recover_resumed_statements(words, pack))
    alternatives.extend(recover_interrupted_statements(words, pack["cases"]))
    accepted, _ = review_decisions(words, alternatives, edges)
    reviewed, alternatives_count = add_fragments(reviewed, accepted)
    scenes = long_scene_candidates(words, pack["cases"], reviewed)
    scene_statements = recover_literal_scene_statements(words, scenes, pack["cases"])
    accepted_statements, _ = review_decisions(words, scene_statements, edges)
    reviewed, scene_count = add_fragments(reviewed, accepted_statements)
    if opt.sentence_claims:
        from replay_sentence_trial import prefer_corroborated_question_replays, recover_questions_in_scene_replays

        questions = recover_questions_in_scene_replays(words, scenes, edges, opt.nli)
        accepted_questions, _ = review_decisions(words, questions, edges)
        reviewed, question_count, restored = prefer_corroborated_question_replays(reviewed, accepted_questions)
        print("Questions recovered inside scene replays / conflicting cuts held:", question_count, restored, flush=True)
    held_fragments = recover_between_literal_supports(words, reviewed, edges)
    accepted_fragments, _ = review_decisions(words, held_fragments, edges)
    reviewed, joined_fragments = add_fragments(reviewed, accepted_fragments)
    if opt.e5:
        from replay_e5 import build_e5_review

        print("Searching block openings with E5.", flush=True)
        e5_rows, e5_proposals = build_e5_review(words, pack["cases"], reviewed, opt.e5, opt.nli)
        applied_ranges = set()
        if opt.e5_apply:
            accepted_e5, _ = review_decisions(words, e5_proposals, edges)
            old_ranges = {(item["first"], item["stop"]) for item in reviewed}
            reviewed, added_e5 = add_fragments(reviewed, accepted_e5)
            applied_ranges = {(item["first"], item["stop"], item["support"]["later"], item["support"]["later_stop"])
                              for item in reviewed if (item["first"], item["stop"]) not in old_ranges}
        else:
            added_e5 = 0
        for row in e5_rows:
            row["selected"] = (row["first"], row["stop"], row["later"], row["later_stop"]) in applied_ranges
        save(opt.output / "e5-review.json", dict(input_sha256=source_hash, candidates=e5_rows,
                                                added_to_plan=added_e5))
        print("E5 candidates / corroborated / added:", len(e5_rows), len(e5_proposals), added_e5, flush=True)
    ordered = recover_ordered_openings(words, pack["cases"])
    accepted_ordered, _ = review_decisions(words, ordered, edges)
    reviewed, added_ordered = add_fragments(reviewed, accepted_ordered)
    print("Ordered partial retakes found / added:", len(ordered), added_ordered, flush=True)
    print("Fragments matched between two retained clauses:", joined_fragments, flush=True)
    print("Statements recovered inside long scene replays:", scene_count, flush=True)
    resolved = {(e["first"], e["stop"]) for e in reviewed}
    rejected = [entry for entry in rejected if (entry["first"], entry["stop"]) not in resolved]
    print("Retakes corroborated by exchange or restart:", alternatives_count, flush=True)
    plan=compile_plan(words,edges,source_hash,reviewed,gaps)
    save(opt.output/"plan.json",plan)
    compiled=apply_review(opt.output/"plan.json",source_hash,words,edges)
    save(opt.output/"edits.json",dict(version="trial",input_sha256=source_hash,
         model_sha256=digest(opt.model),case_word_indices=edges,edits=compiled,
         geometry="embedded_cuts" if "autodd_geometry" in payload else "linguistic_anchors",
         review_only_speech=rejected,
         review_only_gaps=[{"start_ms":g["start_ms"],"end_ms":g["end_ms"],"score":g["prob"]}
                           for g in gaps if g["prob"]>=.55]))
    save(opt.output/"audit.json",audit_ranges(words,compiled))
    save(opt.output/"scene-review.json", {
         "input_sha256": source_hash,
         "candidates": long_scene_candidates(words, pack["cases"], compiled),
    })
    save(opt.output/"RUBA.json",output_ruba(payload,words,compiled))
    print("cuts",len(compiled),"partial",fragment_count,"recovered",recovered_count,"linked",linked_count,"contiguous",contiguous_count,"transcript",source_hash,"result",digest(opt.output/"RUBA.json"))


if __name__=="__main__":
    main()
