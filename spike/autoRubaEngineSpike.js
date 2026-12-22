const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const autoRuba = require("../core/autoRuba");

const oldLocal = process.env.LOCALAPPDATA;
const oldProfile = process.env.USERPROFILE;
const temp = fs.mkdtempSync(path.join(os.tmpdir(), "auto-ruba-engine-"));
const extension = path.join(temp, "extension");
const bundled = path.join(extension, "autodd");
const legacy = path.join(temp, "local", "AutoFish", "AutoDD");
const bundledScript = path.join(bundled, "run_autodd.py");
const legacyScript = path.join(legacy, "run_autodd.py");

function makeEngine(root, withModels) {
  fs.mkdirSync(root, { recursive: true });
  fs.writeFileSync(path.join(root, "run_autodd.py"), "");
  if (withModels) {
    fs.writeFileSync(path.join(root, "model.json"), "{}");
    fs.mkdirSync(path.join(root, "nli"), { recursive: true });
    fs.writeFileSync(path.join(root, "nli", "model.safetensors"), "");
  }
}

try {
  process.env.LOCALAPPDATA = path.join(temp, "local");
  process.env.USERPROFILE = path.join(temp, "profile");
  makeEngine(bundled, false);
  makeEngine(legacy, true);

  assert.equal(autoRuba.installedEngine(extension), bundledScript,
    "prefer the current bundled code to an older engine that has weights");
  assert.equal(autoRuba.installedModels(extension), legacy,
    "reuse the installed external model files with the bundled engine");

  makeEngine(bundled, true);
  assert.equal(autoRuba.installedModels(extension), bundled,
    "prefer models installed alongside the bundled engine");

  fs.unlinkSync(bundledScript);
  assert.equal(autoRuba.installedEngine(extension), legacyScript,
    "fall back to a legacy engine only when bundled code is absent");
} finally {
  if (oldLocal === undefined) delete process.env.LOCALAPPDATA;
  else process.env.LOCALAPPDATA = oldLocal;
  if (oldProfile === undefined) delete process.env.USERPROFILE;
  else process.env.USERPROFILE = oldProfile;
  fs.rmSync(temp, { recursive: true, force: true });
}

console.log("AutoDD engine selection: bundled code and reusable model weights passed.");
