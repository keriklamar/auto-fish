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

function runParse(docx, words, opts = {}) {
  const fps = opts.fps || 25;
  if (!Number.isFinite(fps) || fps <= 0) throw new Error("Проверь частоту кадров.");
  // Half-up rounding remains stable after an odd number of frames of shift.
  const frame = t => Math.round(Math.round(t * fps * 1e7) / 1e7);
  const doc = docx.blocks.map((b, i) => source(b, i, false));
  const lines = segments(words);
  const matches = match(doc, lines);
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
    else matched++;
    if (m && m.block) {
      const shifted = Object.assign({}, m.block, {start: line.start, end: line.end});
      annotations.push(...findAnnotations(shifted));
      for (const text of notes.get(m.block.end) || []) standalone_notes.push({start: line.end, text});
    }
    let pos = 0;
    const allRed = m && !m.colors.includes("0");
    if (allRed) full++;
    else if (m && m.colors.includes("1")) partial++;
    line.list.forEach((word, k) => {
      const size = key(word.text).length;
      const paint = m ? m.colors.slice(pos, pos + size) : "";
      pos += size;
      const mixed = paint.includes("1") && paint.includes("0");
      if (mixed) review(line, "Часть слова выделена красным: " + word.text, word.start);
      const red = !!m && !mixed && paint.includes("1");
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
  return {cuts, flagged, annotations, standalone_notes, stats: {
    n_blocks: lines.length, matched, n_full_red: full, n_partial_matched: partial,
    n_partial_failed: flagged.length, removed, kept: expected.length,
    n_final_cuts: cuts.length, total_cut_seconds: plan.reduce((v,[a,b]) => v+b-a,0)/fps
  }};
}

module.exports = {runParse, findAnnotations};
