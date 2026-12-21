"use strict";

const { diffArrays } = require("diff");
const { secToTc } = require("./timecode");
const { norm, isMarker } = require("./parseDocx");

function findAnnotations(block) {
  const words = block.words;
  const n = words.length;
  if (n === 0) return [];
  const dur = block.end - block.start;
  const out = [];
  let i = 0;
  while (i < n) {
    if (isMarker(words[i][0])) {
      let j = i;
      const parts = [];
      while (j < n && isMarker(words[j][0])) {
        parts.push(words[j][0]);
        j++;
      }
      const approxTime = block.start + (i / n) * dur;
      out.push({ start: approxTime, text: parts.join(" ") });
      i = j;
    } else {
      i++;
    }
  }
  return out;
}


function key(s) { return norm(s).replace(/ё/g, "е"); }

// A Word run can end inside a spoken word. Keep one colour per character.
function source(block, index, omitNotes) {
  let text = "", colors = "";
  for (const [raw, red] of block.words) {
    if (omitNotes && isMarker(raw)) continue;
    const token = key(raw);
    text += token;
    colors += (red ? "1" : "0").repeat(token.length);
  }
  return { text, colors, index, block };
}

function segments(words) {
  const groups = new Map();
  for (const w of words) {
    if (!key(w.text)) continue;
    if (!Number.isFinite(w.start) || !Number.isFinite(w.end) || w.start < 0 || w.end <= w.start)
      throw new Error("Проверь время слов в JSON.");
    if (!groups.has(w.segment)) groups.set(w.segment, []);
    groups.get(w.segment).push(w);
  }
  return Array.from(groups.values(), list => {
    const first = list[0], last = list[list.length - 1];
    const start = Number.isFinite(first.segmentStart) ? Math.min(first.segmentStart, first.start) : first.start;
    const end = Number.isFinite(last.segmentEnd) ? Math.max(last.segmentEnd, last.end) : last.end;
    return { list, start, end, text: list.map(w => key(w.text)).join("") };
  });
}

// Allow insertions made only in Word, between two uniquely aligned lines.
// Require an unambiguous colour even when the inserted text repeats letters.
function withoutInsertions(s, text) {
  const limit = Math.min(24, Math.floor(text.length / 5));
  if (s.text.length <= text.length || s.text.length - text.length > limit) return null;
  const changes = diffArrays(s.text.split(""), text.split(""), {maxEditLength:limit});
  if (!changes || changes.some(c => c.added)) return null;
  let left = -1, right = s.text.length, colors = "";
  const latest = [];
  for (let k=text.length-1; k>=0; k--) {
    right = s.text.lastIndexOf(text[k], right-1);
    latest[k] = right;
  }
  for (let k=0; k<text.length; k++) {
    left = s.text.indexOf(text[k], left+1);
    for (let j=left; j<=latest[k]; j++)
      if (s.text[j] === text[k] && s.colors[j] !== s.colors[left]) return null;
    colors += s.colors[left];
  }
  return {index:s.index, block:s.block, colors};
}

// Never use Word timestamps for cutting. Resolve repeated lines by contiguous
// neighbours on both sides. A tie with conflicting colours is a review item.
function match(doc, lines) {
  const index = new Map(), fallback = new Map();
  function add(map, item) {
    if (!item.text) return;
    if (!map.has(item.text)) map.set(item.text, []);
    map.get(item.text).push(item);
  }
  doc.forEach((s, i) => {
    add(index, s);
    if (s.block.words.some(w => isMarker(w[0]))) add(fallback, source(s.block, i, true));
  });
  const found = lines.map((line, i) => {
    let choices = index.get(line.text) || fallback.get(line.text) || [];
    if (!choices.length) return null;
    // An isolated short reply may belong to another episode.
    if (line.text.length < 10 && doc.length > 1 && !choices.some(s =>
      [-1,1].some(d => lines[i+d] && doc[s.index+d] && lines[i+d].text === doc[s.index+d].text)))
      return null;
    if (choices.length > 1) {
      for (let distance = 1; distance <= 8 && choices.length > 1; distance++) {
        const adjacent = choices.filter(s => [-distance, distance].every(delta =>
          !lines[i + delta] || (doc[s.index + delta] &&
            doc[s.index + delta].text === lines[i + delta].text)));
        if (!adjacent.length) break;
        choices = adjacent;
      }
    }
    const first = choices[0];
    if (choices.some(s => s.colors !== first.colors)) return null;
    return choices.length === 1 ? first : { colors: first.colors };
  });
  return found.map((m,i) => {
    if (m || !found[i-1] || !found[i+1] ||
        found[i-1].index + 2 !== found[i+1].index) return m;
    return withoutInsertions(doc[found[i-1].index+1], lines[i].text);
  });
}

// Locate unique, verbatim stretches across paragraph and speaker boundaries.
// No timestamp from Word enters this index. The same phrase in two places
// needs more context, and moved passages can have different offsets.
function alignText(doc, lines, exact) {
  const size = 18;
  const text = doc.map(d => d.text).join("");
  const colors = doc.map(d => d.colors).join("");
  const speech = lines.map(l => l.text).join("");
  const boundaries = new Set([0]);
  let wordEnd=0;
  for (const l of lines) for (const w of l.list) {
    wordEnd+=key(w.text).length;
    boundaries.add(wordEnd);
  }
  const index = new Map();
  for (let i=0; i+size<=text.length; i++) {
    const k=text.slice(i,i+size);
    index.set(k,index.has(k) ? -1 : i);
  }
  const freq=new Map();
  for (const d of doc) freq.set(d.text,(freq.get(d.text)||0)+1);
  const spans=[];
  for (let j=0; j+size<=speech.length; j++) {
    const i=index.get(speech.slice(j,j+size));
    if (!(i>=0)) continue;
    const prev=spans[spans.length-1];
    if (prev && prev.offset===i-j && prev.end>=j) prev.end=j+size;
    else spans.push({start:j, end:j+size, offset:i-j});
  }
  const paint = Array(speech.length).fill("?");
  function put(j, color) {
    if (paint[j]==="?") paint[j]=color;
    else if (paint[j]!==color) paint[j]="!";
  }
  for (const span of spans) {
    for (let j=span.start;j<span.end;j++) put(j, colors[j+span.offset]);
  }
  // Recover punctuation-independent substitutions and word endings only
  // between nearby anchors in the same order. Pure extra dialogue stays put.
  for (let n=1;n<spans.length;n++) {
    const prev=spans[n-1], next=spans[n];
    const a=prev.end, b=next.start, x=a+prev.offset, y=b+next.offset;
    if (a>=b || x>y || Math.max(b-a,y-x)>350 || Math.abs((b-a)-(y-x))>28) continue;
    const changes=diffArrays(text.slice(x,y).split(""),speech.slice(a,b).split(""),{maxEditLength:48});
    if (!changes) continue;
    let u=x,v=a;
    for (let k=0;k<changes.length;) {
      const part=changes[k];
      if (!part.added && !part.removed) {
        for(let l=0;l<part.count;l++) put(v++,colors[u++]);
        k++;
        continue;
      }
      const from=u, at=v;
      while(k<changes.length && (changes[k].removed || changes[k].added)) {
        const c=changes[k++];
        if(c.added) v+=c.count;
        else u+=c.count;
      }
      if (v===at || v-at>10 || u-from>12) continue;
      // Do not infer the colour across a red/keep boundary.
      const region=colors.slice(Math.max(0,from-1),u+1);
      if (new Set(region).size===1 && (u>from || (v-at<=2 && !(boundaries.has(at) && boundaries.has(v)))))
        for(let j=at;j<v;j++) put(j,region[0]);
    }
  }
  // Match a prefix/suffix at the edge of a long inserted passage without
  // extending a colour into the unrecognised material.
  for (let n=0;n<spans.length;n++) {
    const s=spans[n];
    let j=s.start-1;
    while(j>=0 && speech[j]===text[j+s.offset] && paint[j]==="?") {
      put(j,colors[j+s.offset]); j--;
    }
    j=s.end;
    while(j<speech.length && speech[j]===text[j+s.offset] && paint[j]==="?") {
      put(j,colors[j+s.offset]); j++;
    }
  }
  let pos=0;
  return lines.map((line,i)=>{
    const start=pos;
    pos+=line.text.length;
    const m=exact[i];
    if (m) return m;
    const mapped=paint.slice(start,pos).join("");
    if (!/[01]/.test(mapped)) return null;
    // A single re-transcribed line may replace two red paragraphs. Accept
    // a whole-line decision only between two unique exact neighbours, with
    // no keep colour anywhere in the gap and no unmatched extension.
    const prev=exact[i-1], next=exact[i+1];
    if (mapped.includes("?") && !/[0!]/.test(mapped) && prev && next &&
        prev.index+1 < next.index && next.index-prev.index <= 4 &&
        lines[i-1].text.length>=18 && lines[i+1].text.length>=18 &&
        doc[prev.index].text === lines[i-1].text && doc[next.index].text === lines[i+1].text &&
        doc[prev.index].text !== doc[next.index].text &&
        freq.get(lines[i-1].text)===1 && freq.get(lines[i+1].text)===1) {
      const gap=doc.slice(prev.index+1,next.index);
      const ref=gap.map(d=>d.text).join("");
      const size=line.text.length;
      const supported=mapped.split("1").length-1;
      if (size>=35 && size<=ref.length && size>=ref.length*0.85 &&
          supported>=0.7*size && !/\?{12}/.test(mapped) &&
          gap.every(d=>/^1+$/.test(d.colors)) &&
          !ref.includes(line.text) && !line.text.includes(ref)) {
        const edits=diffArrays(ref.split(""), line.text.split(""),{maxEditLength:48});
        const same=edits && edits.filter(p=>!p.added && !p.removed);
        if (same && same.filter(c=>c.count>=8).length>=2 &&
            same.reduce((n,c)=>n+c.count,0)>=0.65*size)
          return {colors:"1".repeat(size),aligned:true,whole:true};
      }
    }
    return {colors:mapped, aligned:true, uncertain:/[?!]/.test(mapped)};
  });
}

function runParse(docx, words, opts = {}) {
  const fps = opts.fps || 25;
  if (!Number.isFinite(fps) || fps <= 0) throw new Error("Проверь частоту кадров.");
  // Half-up rounding remains stable after an odd number of frames of shift.
  const frame = t => Math.round(Math.round(t * fps * 1e7) / 1e7);
  const doc = docx.blocks.map((b, i) => source(b, i, false));
  const lines = segments(words);
  const matches = alignText(doc, lines, match(doc, lines));
  const flagged = [], annotations = [], standalone_notes = [], tokens = [];
  const notes = new Map();
  for (const note of docx.notes || []) {
    if (!notes.has(note.start)) notes.set(note.start, []);
    notes.get(note.start).push(note.text);
  }
  let full = 0, partial = 0, matched = 0;
  function review(line, reason, start) {
    flagged.push({ start: start == null ? line.start : start, end: line.end, red_text: reason,
      block_tc: secToTc(line.start, fps) + " – " + secToTc(line.end, fps),
      block_text: line.list.map(w => w.text).join(" "), speaker: "" });
  }
  lines.forEach((line, i) => {
    const m = matches[i];
    if (!m) review(line, "Нет однозначного совпадения с Word");
    else if (m.uncertain) review(line, "Часть текста отличается от Word");
    else matched++;
    if (m && m.block) {
      const shifted = Object.assign({}, m.block, {start: line.start, end: line.end});
      annotations.push(...findAnnotations(shifted));
      for (const text of notes.get(m.block.end) || []) standalone_notes.push({start: line.end, text});
    }
    let pos = 0;
    const allRed = m && /^1+$/.test(m.colors);
    if (allRed) full++;
    else if (m && m.colors.includes("1")) partial++;
    line.list.forEach((word, k) => {
      const size = key(word.text).length;
      const paint = m ? m.colors.slice(pos, pos + size) : "";
      pos += size;
      const mixed = paint.includes("1") && paint.includes("0");
      if (mixed) review(line, "Часть слова выделена красным: " + word.text, word.start);
      const red = !!m && /^1+$/.test(paint);
      const a = frame(word.start), b = Math.max(a + 1, frame(word.end));
      tokens.push({line, word, red, a, b,
        left: allRed && !k ? Math.max(0, frame(line.start)) : a,
        right: allRed && k === line.list.length - 1 ? Math.max(b, frame(line.end)) : b });
    });
  });
  tokens.sort((a,b) => a.a - b.a);
  // Only bridge pauses within a red phrase or very short joins. Unmatched
  // words, even one-frame interjections, always interrupt a cut.
  const ranges = [];
  let previous;
  for (const t of tokens) {
    if (t.red) {
      const last = ranges[ranges.length - 1];
      if (previous && previous.red && (previous.line === t.line || t.left - last[1] < 5))
        last[1] = Math.max(last[1], t.right);
      else ranges.push([t.left, t.right]);
    }
    previous = t;
  }
  // Subtract protected speech even if two speakers or segment tails overlap.
  const protectedSpans = [];
  for (const t of tokens) if (!t.red) {
    const last = protectedSpans[protectedSpans.length - 1];
    if (last && last[1] >= t.a) last[1] = Math.max(last[1], t.b);
    else protectedSpans.push([t.a,t.b]);
  }
  const plan = [];
  function append(a,b) {
    if (b <= a) return;
    const last = plan[plan.length - 1];
    if (last && last[1] >= a) last[1] = Math.max(last[1], b);
    else plan.push([a,b]);
  }
  let p = 0;
  for (let [a,b] of ranges.sort((x,y) => x[0]-y[0])) {
    while (p < protectedSpans.length && protectedSpans[p][1] <= a) p++;
    for (let j=p; j<protectedSpans.length && protectedSpans[j][0]<b; j++) {
      append(a,protectedSpans[j][0]);
      a = Math.max(a,protectedSpans[j][1]);
    }
    append(a,b);
  }
  // Replay the final plan against word IDs. Comparing text alone would miss
  // a substituted repeat of the same word.
  const expected = [], actual = [];
  let cursor = 0, removed = 0;
  tokens.forEach((t, id) => {
    while (plan[cursor] && plan[cursor][1] <= t.a) cursor++;
    const cut = plan[cursor];
    const touched = cut && cut[0] < t.b;
    if (!t.red) expected.push(id);
    if (!touched) actual.push(id);
    else if (!t.red) throw new Error("Вырез задевает нужное слово: " + t.word.text);
    if (t.red) {
      if (!touched || cut[0] > t.a || cut[1] < t.b)
        review(t.line, "Общий кадр с соседним словом: " + t.word.text, t.word.start);
      else removed++;
    }
  });
  const check = diffArrays(expected, actual, {maxEditLength: 0});
  if (!check || check.some(c => c.added || c.removed))
    throw new Error("Список оставшихся слов не совпал с разметкой.");
  const cuts = plan.map(([a,b]) => [a/fps,b/fps]);
  const inferred = lines.filter((line,i)=>matches[i] && matches[i].whole)
    .map(line=>secToTc(line.start,fps)+" "+line.list.map(w=>w.text).join(" "));
  return {cuts, flagged, annotations, standalone_notes, inferred, stats: {
    n_blocks: lines.length, matched, whole: matches.filter(m => m && m.whole).length, aligned: matches.filter(m => m && m.aligned).length, n_full_red: full, n_partial_matched: partial,
    n_partial_failed: flagged.length, removed, kept: expected.length,
    n_final_cuts: cuts.length, total_cut_seconds: plan.reduce((v,[a,b]) => v+b-a,0)/fps
  }};
}

module.exports = {runParse, findAnnotations};
