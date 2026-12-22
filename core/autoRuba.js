"use strict";

var fs = require("fs");
var path = require("path");
var spawn = require("child_process").spawn;
var execFile = require("child_process").execFile;

function engineRoots(extension) {
  var roots = [path.join(extension, "autodd")];
  if (process.env.LOCALAPPDATA) {
    roots.push(path.join(process.env.LOCALAPPDATA, "AutoFish", "AutoDD"));
  }
  if (process.env.USERPROFILE) {
    roots.push(path.join(process.env.USERPROFILE, "Documents", "AutoDD-Ruba", "AutoDD-JSON-XML"));
  }
  return roots;
}

function installedEngine(extension) {
  var roots = engineRoots(extension);
  var bundled = path.join(roots[0], "run_autodd.py");
  if (fs.existsSync(bundled)) return bundled;
  var candidates = roots.slice(1).map(function (root) { return path.join(root, "run_autodd.py"); });
  return candidates.find(function (file) {
    return fs.existsSync(file) && fs.existsSync(path.join(path.dirname(file), "nli", "model.safetensors"));
  }) || candidates.find(function (file) { return fs.existsSync(file); }) || "";
}

function installedModels(extension, engine) {
  var roots = engine ? [path.dirname(engine)] : [];
  if (extension) roots = roots.concat(engineRoots(extension));
  return roots.find(function (root) {
    return fs.existsSync(path.join(root, "model.json")) &&
      fs.existsSync(path.join(root, "nli", "model.safetensors"));
  }) || "";
}

function writeFrameCuts(runDir, plan) {
  var rate = plan.fps.split("/").map(Number);
  var fps = rate[0] / (rate.length === 2 ? rate[1] : 1);
  if (!isFinite(fps) || fps <= 0) throw new Error("Неверная частота кадров в плане AutoDD.");
  fs.writeFileSync(path.join(runDir, "af_frame_cuts.json"),
                   JSON.stringify({ fps: fps, cuts: plan.cut_frames }), "utf8");
}

function checkTranscriptCoverage(file, timelineSeconds) {
  if (!isFinite(timelineSeconds) || timelineSeconds <= 0) {
    throw new Error("Premiere не передал длительность активной секвенции. Проверь версию панели и перезапусти Premiere.");
  }
  var transcript = JSON.parse(fs.readFileSync(file, "utf8").replace(/^\uFEFF/, ""));
  var lastSpeech = 0;
  transcript.segments.forEach(function (segment) {
    segment.words.forEach(function (word) {
      if (word.type === "word" && word.text && isFinite(word.start) && isFinite(word.duration)) {
        lastSpeech = Math.max(lastSpeech, Number(word.start) + Number(word.duration));
      }
    });
  });
  function clock(seconds) {
    var sec = Math.floor(seconds);
    return Math.floor(sec / 3600) + ":" + ("0" + Math.floor(sec / 60) % 60).slice(-2) +
      ":" + ("0" + sec % 60).slice(-2);
  }
  if (lastSpeech - timelineSeconds > 0.002) {
    throw new Error("JSON выходит за конец секвенции. Последняя реплика на " + clock(lastSpeech) +
      ", линейка заканчивается на " + clock(timelineSeconds) +
      ". Открой исходную копию секвенции до резки и выбери её JSON.");
  }
}

function run(options) {
  return new Promise(function (resolve, reject) {
    var engine = options.engine;
    if (path.basename(engine).toLowerCase() !== "run_autodd.py" || !fs.statSync(engine).isFile()) {
      throw new Error("Локальная установка AutoDD не найдена.");
    }
    var modelRoot = installedModels(options.extension, engine);
    if (!modelRoot) {
      throw new Error("Не найдены локальные модели AutoDD. Запусти «Set up AutoDD» и дождись завершения настройки.");
    }

    function launch(program, flags) {
      var output = options.output;
      var logPath = path.join(path.dirname(output), "run.log");
      var spawnOptions = {
        cwd: path.dirname(engine),
        env: Object.assign({}, process.env, { PYTHONIOENCODING: "utf-8" }),
        windowsHide: true
      };
      function stage(args) {
        return new Promise(function (done, failed) {
          var child = spawn(program, flags.concat(["-B"], args), spawnOptions);
          var log = "";
          var failedToStart = false;
          [child.stdout, child.stderr].forEach(function (stream) {
            stream.setEncoding("utf8");
            stream.on("data", function (chunk) { log += chunk; });
          });
          child.once("error", function (error) {
            failedToStart = true;
            failed(error);
          });
          child.once("close", function (code) {
            if (failedToStart) return;
            try {
              fs.appendFileSync(logPath, log, "utf8");
              if (code !== 0) {
                var geometryError = log.match(/^AUTODD_GEOMETRY_ERROR: (.+)$/m);
                throw new Error(geometryError ? geometryError[1].trim() :
                  "Сборка остановилась (код " + code + "). Журнал: " + logPath);
              }
              done();
            } catch (error) {
              failed(error);
            }
          });
        });
      }
      var planPath = path.join(output, "FramePlan.json");
      stage([engine, options.json, options.xml, output, "--model", path.join(modelRoot, "model.json"),
             "--nli", path.join(modelRoot, "nli"), "--e5-auto-apply", "--track", "auto",
             "--check-coverage"]).then(function () {
        return stage([path.join(path.dirname(engine), "prepare_frame_plan.py"), options.xml,
                      path.join(output, "input-with-geometry.json"), path.join(output, "edits.json"), planPath]);
      }).then(function () {
        var plan = JSON.parse(fs.readFileSync(planPath, "utf8"));
        var microphoneChecks = (plan.microphone_checks || []).filter(function (row) {
          return row.early_track && row.late_track;
        }).length;
        resolve({ output: output, plan: plan, program: program, pythonFlags: flags, microphoneChecks: microphoneChecks,
                  deferred: plan.review.reduce(function (n, item) { return n + item.edits_ms.length; }, 0) });
      }).catch(reject);
    }

    var interpreters = options.python ? [[options.python, []]] : [["py", ["-3.10"]], ["python", []]];
    function findPython(i) {
      if (i === interpreters.length) {
        reject(new Error("Установи Python 3.10 и перезапусти Premiere. Python должен запускаться через py -3.10 или python."));
        return;
      }
      var program = interpreters[i][0];
      var flags = interpreters[i][1];
      var probe = spawn(program, flags.concat(["-c", "import sys; sys.exit(sys.version_info[:2] != (3, 10))"]),
                        { windowsHide: true, stdio: "ignore" });
      var failedToStart = false;
      probe.once("error", function () {
        failedToStart = true;
        findPython(i + 1);
      });
      probe.once("close", function (code) {
        if (failedToStart) return;
        if (code !== 0) findPython(i + 1);
        else {
          try { launch(program, flags); } catch (error) { reject(error); }
        }
      });
    }
    findPython(0);
  });
}

function verifyApplied(engine, result, before, after) {
  var verifier = path.join(path.dirname(engine), "verify_premiere_ripple.py");
  return new Promise(function (resolve, reject) {
    execFile(result.program, result.pythonFlags.concat(
      ["-B", verifier, before, after, path.join(result.output, "FramePlan.json")]),
    { windowsHide: true, env: Object.assign({}, process.env, { PYTHONIOENCODING: "utf-8" }) },
    function (error, stdout, stderr) {
      try {
        fs.writeFileSync(path.join(result.output, "applied-verification.json"), stdout, "utf8");
        if (error || !JSON.parse(stdout).ripple_geometry_matches) {
          throw new Error(stderr || "Позиции дорожек отличаются от плана.");
        }
        resolve();
      } catch (failure) {
        reject(new Error("Таймлайн изменён, но покадровая сверка не прошла. " + failure.message));
      }
    });
  });
}

module.exports = { run: run, installedEngine: installedEngine, installedModels: installedModels,
                   writeFrameCuts: writeFrameCuts,
                   checkTranscriptCoverage: checkTranscriptCoverage,
                   verifyApplied: verifyApplied };
