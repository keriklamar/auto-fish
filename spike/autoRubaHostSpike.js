// Exercise the real JSX with a small stand-in for Premiere's track and timeline API.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ticksPerFrame = 10160640000;
const time = (frame) => ({ ticks: String(frame * ticksPerFrame) });
const makeTrack = (id, end) => ({
  id, targeted: false, locked: false,
  clips: Object.assign([{
    nodeId: "clip-" + id, projectItem: { nodeId: "source-" + id },
    start: time(0), end: time(end), inPoint: time(0), outPoint: time(end),
  }], { numItems: 1 }),
  isLocked() { return this.locked; },
  isTargeted() { return this.targeted; },
  setTargeted(value) { this.targeted = value; },
});

function fixture() {
  const video = makeTrack("V1", 100);
  const audio = makeTrack("A1", 100);
  audio.setTargeted(true);
  const exports = [];
  const exportedFiles = new Map();
  const runDir = "C:/Temp/AutoFish Test";
  const extracts = [];
  const seq = {
    name: "TEST", sequenceID: "test-id", timebase: ticksPerFrame, end: time(100).ticks,
    zeroPoint: "0", videoTracks: Object.assign([video], { numTracks: 1 }),
    audioTracks: Object.assign([audio], { numTracks: 1 }), in: 0.4, out: 3,
    getInPoint() { return this.in; },
    getOutPoint() { return this.out; },
    getInPointAsTime() { return time(Math.round(this.in * 25)); },
    getOutPointAsTime() { return time(Math.round(this.out * 25)); },
    setInPoint(value) { this.in = value; },
    setOutPoint(value) { this.out = value; },
    exportAsFinalCutProXML(file) {
      exports.push(file);
      exportedFiles.set(file, 100);
    },
  };
  const project = { path: "test.prproj", activeSequence: seq };
  const qeSeq = {
    noop: false,
    extract() {
      assert.equal(video.isTargeted(), true);
      assert.equal(audio.isTargeted(), true);
      const start = Math.round(seq.in * 25);
      const stop = Math.round(seq.out * 25);
      extracts.push([start, stop]);
      if (!this.noop) for (const track of [audio,video]) {
        if (this.skipAudio && track===audio) continue;
        const pieces=[];
        for (const clip of track.clips) {
          const a=Number(clip.start.ticks)/ticksPerFrame, b=Number(clip.end.ticks)/ticksPerFrame;
          const add=(left,right,shift)=>{
            if (right<=left) return;
            const source=Number(clip.inPoint.ticks)/ticksPerFrame-a;
            pieces.push({...clip,start:time(left-shift),end:time(right-shift),
              inPoint:time(left+source),outPoint:time(right+source)});
          };
          add(a,Math.min(start,b),0);
          add(Math.max(stop,a),b,stop-start);
        }
        track.clips=Object.assign(pieces,{numItems:pieces.length});
      }
      if (!this.noop) seq.end = String(Number(seq.end) - (stop - start) * ticksPerFrame);
    },
  };
  const host = {
    app: { project, enableQE() {} }, qe: { project: { getActiveSequence: () => qeSeq } },
    File: function (file) {
      this.fsName = path.win32.normalize(file);
      this.name = path.win32.basename(file);
      const parent = path.win32.dirname(this.fsName);
      this.parent = {
        fsName: parent,
        exists: parent === path.win32.normalize(runDir),
      };
      this.exists = exportedFiles.has(this.fsName);
      this.length = exportedFiles.get(this.fsName) || 0;
    },
  };
  vm.createContext(host);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../host/cut.jsx"), "utf8"), host);
  host.afReadJSON = () => ({ fps: 25, cuts: [[10, 15], [50, 60]] });
  return { host, project, seq, video, audio, qeSeq, exports, extracts, exportedFiles, runDir };
}

{
  const f = fixture();
  assert.equal(f.host.afExportAutoSource(f.runDir), "OK:4");
  assert.equal(f.host.afApplyAutoRuba(f.runDir), "OK:2");
  assert.deepEqual(f.extracts, [[50, 60], [10, 15]]);
  assert.deepEqual(f.exports, ["C:\\Temp\\AutoFish Test\\source.xml", "C:\\Temp\\AutoFish Test\\applied.xml"]);
  assert.equal(f.video.isTargeted(), false);
  assert.equal(f.audio.isTargeted(), true);
  assert.equal(f.seq.getInPoint(), 0.4);
  assert.equal(f.seq.getOutPoint(), 3);
  assert.match(f.host.afApplyAutoRuba(f.runDir), /^ERROR:/);
  assert.equal(f.extracts.length, 2);
}

for (const length of [undefined, 0]) {
  const f = fixture();
  f.seq.exportAsFinalCutProXML = (file) => {
    if (length !== undefined) f.exportedFiles.set(file, length);
    return true;
  };
  assert.match(f.host.afExportAutoSource(f.runDir), /^ERROR:.*source\.xml.*true/);
  assert.match(f.host.afApplyAutoRuba(f.runDir), /^ERROR:/);
  assert.equal(f.extracts.length, 0);
}

for (const change of [
  (f) => { f.project.activeSequence = { ...f.seq, sequenceID: "another" }; },
  (f) => { f.video.clips[0].start = time(1); },
  (f) => { f.audio.locked = true; },
  (f) => { f.host.afReadJSON = () => ({ fps: 30, cuts: [[10, 15]] }); },
  (f) => { f.host.afReadJSON = () => ({ fps: 25, cuts: [[10, 20], [15, 25]] }); },
]) {
  const f = fixture();
  assert.equal(f.host.afExportAutoSource(f.runDir), "OK:4");
  change(f);
  assert.match(f.host.afApplyAutoRuba(f.runDir), /^ERROR:/);
  assert.equal(f.extracts.length, 0);
  assert.equal(f.video.isTargeted(), false);
}

{
  const f = fixture();
  f.qeSeq.noop = true;
  assert.equal(f.host.afExportAutoSource(f.runDir), "OK:4");
  assert.match(f.host.afApplyAutoRuba(f.runDir), /^ERROR: Операция 1.*0 операций.*на 0 кадр.*10 кадр/);
  assert.deepEqual(f.extracts, [[50, 60]]);
  assert.equal(path.win32.basename(f.exports[1]), "partial.xml");
  assert.equal(f.video.isTargeted(), false);
  assert.equal(f.audio.isTargeted(), true);
}

{
  const f = fixture();
  f.seq.getOutPointAsTime = () => time(59);
  assert.equal(f.host.afExportAutoSource(f.runDir), "OK:4");
  assert.match(f.host.afApplyAutoRuba(f.runDir), /In\/Out 50–59 вместо 50–60/);
  assert.deepEqual(f.extracts, []);
  assert.equal(f.exports.length, 1);
}

{
  const f = fixture();
  const start = 415947;
  const end = 416090;
  const ticksPerSecond = 254016000000;
  const ticksPerSample = ticksPerSecond / 48000;
  const samplePosition = (seconds) => Math.floor(seconds * ticksPerSecond / ticksPerSample);
  f.seq.end = time(444202).ticks;
  f.host.afReadJSON = () => ({ fps: 25, cuts: [[start, end]] });
  assert.equal(samplePosition(end * ticksPerFrame / ticksPerSecond), end * 1920 - 1);
  f.qeSeq.extract = () => {
    assert.equal(samplePosition(f.seq.getInPoint()), start * 1920);
    assert.equal(samplePosition(f.seq.getOutPoint()), end * 1920);
    f.seq.end = time(444202 - (end - start)).ticks;
  };
  assert.match(f.host.afExportAutoSource(f.runDir), /^OK:/);
  assert.equal(f.host.afApplyAutoRuba(f.runDir), "OK:1");
}
console.log("AutoDD Host: reverse extraction, synchronization check, stop conditions and track restoration passed (mock).");
{
  const f = fixture();
  f.host.afReadJSON = path => path.endsWith("af_cuts.json") ? [[0.4,0.6],[2,2.4]] : [];
  assert.equal(JSON.parse(f.host.afSnapshotWord("one")).duration,4);
  f.seq.sequenceID = "different";
  assert.match(f.host.autoFishCut(f.runDir,25,"one"),/^ERROR:/);
  assert.equal(f.extracts.length,0);
  f.host.afSnapshotWord("two");
  assert.match(f.host.autoFishCut(f.runDir,25,"one"),/^ERROR:/);
  assert.equal(f.host.autoFishCut(f.runDir,25,"two"),"OK:2:0:6:0");
  assert.deepEqual(f.extracts,[[50,60],[10,15]]);
  assert.equal(f.video.isTargeted(),false);
  assert.equal(f.audio.isTargeted(),true);
  assert.match(f.host.autoFishCut(f.runDir,25,"two"),/^ERROR:/);
}
{
  const f=fixture();
  f.host.afReadJSON=()=>[[0.4,0.6]];
  f.host.afSnapshotWord("verify");
  f.qeSeq.skipAudio=true;
  assert.match(f.host.autoFishCut(f.runDir,25,"verify"),/^ERROR:.*A1/);
  assert.equal(f.video.isTargeted(),false);
}
{
  const f=fixture();
  const expected=f.host.afTrackLayout(f.seq,ticksPerFrame,[]);
  f.audio.clips[0].inPoint=time(1);
  f.audio.clips[0].outPoint=time(101);
  assert.throws(()=>f.host.afVerifyLayout(expected,f.host.afTrackLayout(f.seq,ticksPerFrame,[])),/A1/);
}
