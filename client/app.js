/* app.js — Auto Fish CEP-панель. Мастер по шагам внутри Premiere:
   Шаг 1 (файлы) -> Разобрать -> Шаг 2 (проверка, аккордеон) -> Порезать. */

(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var csi = new CSInterface();

  var nodeRequire =
    (window.cep_node && window.cep_node.require) ||
    (typeof require === "function" ? require : null);

  function setStatus(el, text, kind) {
    el.textContent = text || "";
    el.className = "status" + (kind ? " " + kind : "");
  }
  var status1 = $("status");
  var status2 = $("status2");

  if (!nodeRequire) {
    setStatus(status1,
      "Node.js в панели не включён. Переустанови через install.bat и перезапусти Premiere.",
      "err");
    return;
  }

  var nfs = nodeRequire("fs");
  var npath = nodeRequire("path");

  function extDir() {
    var p = csi.getSystemPath("extension");
    if (p) return p;
    var here = decodeURIComponent(window.location.pathname).replace(/^\/([A-Za-z]:)/, "$1");
    return npath.resolve(npath.dirname(here), "..");
  }
  var EXT = extDir();
  var CORE = npath.join(EXT, "core");
  var RUN_DIR = npath.join(EXT, "run");

  var mods = {};
  try {
    ["parseDocx", "parseTranscript", "analyze", "timecode", "runfiles", "markers", "peakAnalyze"].forEach(function (n) {
      mods[n] = nodeRequire(npath.join(CORE, n + ".js"));
    });
  } catch (e) {
    setStatus(status1, "Не удалось загрузить ядро:\n" + e.message + "\nEXT=" + EXT, "err");
    return;
  }
  var secToTc = mods.timecode.secToTc;

  // ---------- состояние ----------
  var st = { docxPath: "", jsonPath: "", fps: 25, hasSeq: false, result: null };

  // подстраховка: если ScriptPath не подхватил cut.jsx — грузим явно
  csi.evalScript(
    '(typeof autoFishCut === "function") ? "ok" : $.evalFile(' +
      JSON.stringify(npath.join(EXT, "host", "cut.jsx").replace(/\\/g, "/")) +
      ")",
    function () {}
  );

  // ---------- инфо о секвенции ----------
  function clampFps(f) {
    return isFinite(f) && f >= 1 && f <= 1000 ? f : 25;
  }
  csi.getSeqInfo(function (info) {
    st.hasSeq = !!info.hasSeq;
    if (info.hasSeq) {
      st.fps = clampFps(info.fps);
      var shown = Math.round(st.fps * 1000) / 1000;
      $("seq-line").textContent = "Секвенция: " + (info.name || "?") + " · " + shown + " fps";
    } else {
      $("seq-line").textContent = "⚠ Нет активной секвенции — открой её, потом переоткрой панель.";
    }
    refreshCutBtn();
  });

  // ---------- выбор файлов ----------
  function setDocx(p) {
    st.docxPath = p;
    var el = $("path-docx");
    el.textContent = p || "не выбран";
    el.classList.toggle("set", !!p);
    refreshParseBtn();
  }
  function setJson(p) {
    st.jsonPath = p;
    var el = $("path-json");
    el.textContent = p || "не выбран";
    el.classList.toggle("set", !!p);
    refreshParseBtn();
  }
  function refreshParseBtn() {
    $("btn-parse").disabled = !(st.docxPath && st.jsonPath);
  }

  $("pick-docx").addEventListener("click", function () { $("file-docx").click(); });
  $("pick-json").addEventListener("click", function () { $("file-json").click(); });
  $("file-docx").addEventListener("change", function (e) {
    var f = e.target.files && e.target.files[0];
    if (f && f.path) setDocx(f.path);
    e.target.value = ""; // чтобы повторный выбор того же файла тоже сработал
  });
  $("file-json").addEventListener("change", function (e) {
    var f = e.target.files && e.target.files[0];
    if (f && f.path) setJson(f.path);
    e.target.value = "";
  });

  // ---------- авто-рыба ----------
  var autoRuba = nodeRequire(npath.join(CORE, "autoRuba.js"));
  var autoJson = "";
  var autoBusy = false;
  var autoStatus = $("status-ruba");

  function callAutoHost(name, runDir) {
    return new Promise(function (resolve, reject) {
      var arg = JSON.stringify(runDir.replace(/\\/g, "/"));
      csi.evalScript(name + "(" + arg + ")", function (reply) {
        if (typeof reply === "string" && reply.indexOf("OK:") === 0) resolve(reply.slice(3));
        else reject(new Error(reply || "Premiere не ответил."));
      });
    });
  }

  function refreshAutoRuba() {
    var label = $("path-ruba-json");
    label.textContent = autoJson || "не выбран";
    label.title = autoJson;
    label.classList.toggle("set", !!autoJson);
    $("pick-ruba-json").disabled = autoBusy;
    $("btn-ruba").disabled = autoBusy || !autoJson;
  }

  $("pick-ruba-json").addEventListener("click", function () { $("file-ruba-json").click(); });
  $("file-ruba-json").addEventListener("change", function (event) {
    var file = event.target.files && event.target.files[0];
    if (file && file.path) {
      autoJson = file.path;
      setStatus(autoStatus, "");
    }
    event.target.value = "";
    refreshAutoRuba();
  });

  $("btn-ruba").addEventListener("click", function () {
    if (autoBusy || !autoJson) return;
    var engine = autoRuba.installedEngine(EXT);
    if (!engine) {
      setStatus(autoStatus, "AutoDD не установлен. Запусти обновление Auto Fish.", "err");
      return;
    }
    var modelRoot = autoRuba.installedModels(EXT);
    if (!modelRoot) {
      setStatus(autoStatus, "Модели AutoDD не найдены. Запусти «Set up AutoDD» и дождись завершения настройки.", "err");
      return;
    }
    var selectedJson = autoJson;
    var runDir;
    try {
      runDir = nfs.mkdtempSync(npath.join(nodeRequire("os").tmpdir(), "AutoFish-RUBA-"));
    } catch (error) {
      setStatus(autoStatus, error.message, "err");
      return;
    }
    autoBusy = true;
    autoJson = "";
    refreshAutoRuba();
    var stage;
    var started = Date.now();
    var progress = $("ruba-progress");
    var timer = $("ruba-timer");
    function tick() {
      var seconds = Math.floor((Date.now() - started) / 1000);
      var minutes = Math.floor(seconds / 60);
      var rest = seconds % 60;
      timer.textContent = stage + " · " + (minutes < 10 ? "0" : "") + minutes + ":" +
                          (rest < 10 ? "0" : "") + rest;
    }
    function setStage(phase, text) {
      progress.dataset.phase = phase;
      stage = text;
      tick();
    }
    progress.hidden = false;
    setStage("check", "Получаю таймлайн");
    setStatus(autoStatus, "");
    var interval = window.setInterval(tick, 1000);
    var result;
    var applying = false;

    callAutoHost("afExportAutoSource", runDir).then(function (duration) {
      autoRuba.checkTranscriptCoverage(selectedJson, Number(duration));
      setStage("search", "Ищу дубли");
      return autoRuba.run({ engine: engine, extension: EXT, json: selectedJson, xml: npath.join(runDir, "source.xml"),
                            output: npath.join(runDir, "Result") });
    }).then(function (built) {
      result = built;
      if (!built.plan.cut_frames.length) {
        setStatus(autoStatus, "Готовых вырезов: 0. На проверку: " + built.deferred +
          ". Сверено по петличкам: " + built.microphoneChecks + ".", "ok");
        return null;
      }
      autoRuba.writeFrameCuts(runDir, built.plan);
      setStage("cut", "Режу таймлайн");
      applying = true;
      return callAutoHost("afApplyAutoRuba", runDir);
    }).then(function (applied) {
      if (applied === null) return;
      setStage("check", "Сверяю дорожки");
      return autoRuba.verifyApplied(engine, result, npath.join(runDir, "source.xml"),
                                   npath.join(runDir, "applied.xml")).then(function () {
        setStatus(autoStatus, "Вырезано диапазонов: " + applied +
          ". На проверку: " + result.deferred + ". Сверено по петличкам: " + result.microphoneChecks + ".", "ok");
      });
    }).catch(function (error) {
      if (!applying) autoJson = selectedJson;
      setStatus(autoStatus, error.message + "\nПапка прогона: " + runDir, "err");
    }).then(function () {
      window.clearInterval(interval);
      progress.hidden = true;
      autoBusy = false;
      refreshAutoRuba();
    });
  });

  // ---------- drag & drop ----------
  var dz = $("dropzone");
  ["dragenter", "dragover"].forEach(function (ev) {
    dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.add("drag"); });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.remove("drag"); });
  });
  dz.addEventListener("drop", function (e) {
    var files = e.dataTransfer && e.dataTransfer.files;
    if (!files) return;
    for (var i = 0; i < files.length; i++) {
      var p = files[i].path || "";
      if (/\.docx$/i.test(p)) setDocx(p);
      else if (/\.json$/i.test(p)) setJson(p);
    }
  });

  // ---------- разбор ----------
  $("btn-parse").addEventListener("click", function () {
    if (!st.docxPath || !st.jsonPath) return;
    var btn = $("btn-parse");
    btn.disabled = true;
    btn.textContent = "Разбираю…";
    setStatus(status1, "");

    Promise.resolve()
      .then(function () { return mods.parseDocx.parseDocxFile(st.docxPath, st.fps); })
      .then(function (docxResult) {
        if (!docxResult.blocks.length) {
          throw new Error(
            "В доке не найдено ни одного таймкод-блока (формат «ЧЧ:ММ:СС:КК — ЧЧ:ММ:СС:КК» " +
              "или «ММ:СС — ММ:СС»). Проверь, что это транскрипт-экспорт из Premiere, " +
              "а не пустой/переформатированный файл."
          );
        }
        var words = mods.parseTranscript.loadTranscriptFile(st.jsonPath);
        st.result = mods.analyze.runParse(docxResult, words, { fps: st.fps });
        renderStep2(st.result);
        goStep(2);
      })
      .catch(function (e) {
        setStatus(status1, "" + (e && e.message ? e.message : e), "err");
      })
      .then(function () {
        btn.disabled = false;
        btn.textContent = "Разобрать";
      });
  });

  // ---------- шаги ----------
  function goStep(n) {
    $("step1").hidden = n !== 1;
    $("step2").hidden = n !== 2;
    $("step3").hidden = n !== 3;
    Array.prototype.forEach.call(document.querySelectorAll("#steps .step"), function (s) {
      s.classList.toggle("active", s.getAttribute("data-step") === String(n));
    });
  }
  $("btn-back").addEventListener("click", function () { goStep(1); });

  // ---------- аккордеон ----------
  Array.prototype.forEach.call(document.querySelectorAll(".acc"), function (acc) {
    var head = acc.querySelector(".acc-head");
    var body = acc.querySelector(".acc-body");
    head.addEventListener("click", function () {
      if (acc.classList.contains("empty")) return;
      var willOpen = body.hidden;
      body.hidden = !willOpen;
      head.classList.toggle("open", willOpen);
    });
  });

  // ---------- рендер шага 2 ----------
  var STAT_LABELS = [
    ["n_blocks", "Блоков (реплик)"],
    ["n_full_red", "Полностью красных"],
    ["n_partial_matched", "Частично красных — сматчено"],
    ["n_partial_failed", "Частично красных — НЕ сматчено"],
    ["n_final_cuts", "Итоговых диапазонов реза"],
    ["total_cut_seconds", "Суммарно вырежется"],
  ];

  function renderStep2(r) {
    var rows = $("stats-rows");
    rows.innerHTML = "";
    STAT_LABELS.forEach(function (pair) {
      var v = r.stats[pair[0]];
      if (pair[0] === "total_cut_seconds") v = v.toFixed(1) + " с (" + (v / 60).toFixed(1) + " мин)";
      var tr = document.createElement("tr");
      tr.innerHTML = "<td></td><td></td>";
      tr.children[0].textContent = pair[1];
      tr.children[1].textContent = v;
      rows.appendChild(tr);
    });

    renderRows("flagged", r.flagged, true);
    renderRows("notes", r.standalone_notes, false);
    renderRows("ann", r.annotations, false);

    setStatus(status2, "");
    var btn = $("btn-cut");
    btn.textContent = "Порезать секвенцию";
    btn.onclick = doCut;
    refreshCutBtn();

    Array.prototype.forEach.call(document.querySelectorAll(".acc"), function (acc) {
      acc.querySelector(".acc-body").hidden = true;
      acc.querySelector(".acc-head").classList.remove("open");
    });
  }

  function refreshCutBtn() {
    var btn = $("btn-cut");
    if (!btn) return;
    if (!st.hasSeq) {
      btn.disabled = true;
      btn.title = "Нет активной секвенции";
      if (!$("status2").textContent) setStatus($("status2"), "Открой секвенцию в Premiere и переоткрой панель.", "err");
    } else if (st.result) {
      btn.disabled = false;
      btn.title = "";
    }
  }

  function markAcc(key, count) {
    var acc = document.querySelector('.acc[data-key="' + key + '"]');
    if (!acc) return;
    var cnt = acc.querySelector(".ac-cnt");
    if (cnt) cnt.textContent = count;
    acc.classList.toggle("has", count > 0);
    acc.classList.toggle("empty", count === 0);
  }

  function renderRows(cat, items, isFlagged) {
    var host = $("rows-" + cat);
    host.innerHTML = "";
    var bulk = $("bulk-" + cat);

    items.forEach(function (it) {
      var row = document.createElement("div");
      row.className = "row";

      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = bulk.checked;

      var tc = document.createElement("span");
      tc.className = "tc";
      tc.textContent = secToTc(it.start, st.fps).slice(0, 8);

      var inp = document.createElement("input");
      inp.className = "marker";
      inp.type = "text";
      inp.value = isFlagged ? it.red_text : it.text;

      row.appendChild(cb);
      row.appendChild(tc);
      row.appendChild(inp);

      if (isFlagged) {
        var sub = document.createElement("div");
        sub.className = "sub";
        sub.textContent = it.block_tc + "  ·  " + (it.speaker || "—") + "\n" + it.block_text;
        row.appendChild(sub);
      }

      row._item = it;
      row._cb = cb;
      row._inp = inp;
      host.appendChild(row);
    });

    bulk.onchange = function () {
      Array.prototype.forEach.call(host.querySelectorAll(".row"), function (row) {
        row._cb.checked = bulk.checked;
      });
    };

    markAcc(cat, items.length);
  }

  function collectRows(cat, isFlagged) {
    var out = [];
    Array.prototype.forEach.call($("rows-" + cat).querySelectorAll(".row"), function (row) {
      if (!row._cb.checked) return;
      var patch = isFlagged ? { red_text: row._inp.value } : { text: row._inp.value };
      out.push(Object.assign({}, row._item, patch));
    });
    return out;
  }

  // ---------- резка ----------
  function doCut() {
    if (!st.result) return;
    if (!st.hasSeq) { refreshCutBtn(); return; }
    if (!window.confirm(
      "Секвенция должна быть в ИСХОДНОМ, ещё не порезанном виде.\n" +
      "Резка не отменяется одной Ctrl+Z (много шагов) — если не уверен, сделай дубль секвенции.\n\nПорезать сейчас?"
    )) return;

    var btn = $("btn-cut");
    btn.disabled = true;
    btn.textContent = "Режу…";
    setStatus(status2, "Идёт резка — это может занять до минуты. Не трогай Premiere.");

    var cuts = st.result.cuts;
    var flagged = mods.markers.remapMarkers(collectRows("flagged", true), cuts);
    var notes = mods.markers.remapMarkers(collectRows("notes", false), cuts);
    var ann = mods.markers.remapMarkers(collectRows("ann", false), cuts);

    try {
      mods.runfiles.writeRunFiles(RUN_DIR, { cuts: cuts, flagged: flagged, notes: notes, ann: ann });
    } catch (e) {
      setStatus(status2, "Ошибка подготовки:\n" + e.message, "err");
      btn.disabled = false;
      btn.textContent = "Порезать секвенцию";
      return;
    }

    var arg = JSON.stringify(RUN_DIR.replace(/\\/g, "/"));
    csi.evalScript("autoFishCut(" + arg + ", " + st.fps + ")", function (res) {
      if (res && res.indexOf("OK:") === 0) {
        var p = res.split(":");
        setStatus(status2, "Готово. Вырезано диапазонов: " + p[1] + ", маркеров: " + p[2] + ". Проверь таймлайн.", "ok");
        btn.disabled = false;
        btn.textContent = "В начало";
        btn.onclick = function () {
          st.result = null;
          setStatus(status2, "");
          goStep(1);
        };
      } else {
        setStatus(status2, "Резка не выполнена: " + res, "err");
        btn.disabled = false;
        btn.textContent = "Порезать секвенцию";
      }
    });
  }

  // ---------- пики громкости на выбранной аудиодорожке ----------
  var stPeak = { cuts: [], envelopes: null, combinedPoints: null };

  function peakTime(sec) {
    return secToTc(sec, st.fps).slice(0, 8) + " (" + sec.toFixed(1) + " с)";
  }

  function renderPeakRows(cuts) {
    stPeak.cuts = cuts;
    var host = $("rows-peaks");
    host.innerHTML = "";
    cuts.forEach(function (range) {
      var row = document.createElement("div");
      row.className = "row";
      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = true;
      var start = document.createElement("span");
      start.className = "tc";
      start.textContent = peakTime(range[0]);
      var end = document.createElement("span");
      end.className = "marker";
      end.textContent = "→ " + peakTime(range[1]) + " · " + (range[1] - range[0]).toFixed(1) + " с";
      row.appendChild(checkbox);
      row.appendChild(start);
      row.appendChild(end);
      row._cb = checkbox;
      row._range = range;
      host.appendChild(row);
    });
    var total = cuts.reduce(function (sum, range) { return sum + range[1] - range[0]; }, 0);
    $("peak-summary").hidden = false;
    $("peak-summary").textContent = "Диапазонов: " + cuts.length + " · всего: " +
      total.toFixed(1) + " с (" + (total / 60).toFixed(1) + " мин).";
    $("btn-peak-cut").hidden = cuts.length === 0;
  }

  function collectPeakCuts() {
    var cuts = [];
    Array.prototype.forEach.call($("rows-peaks").querySelectorAll(".row"), function (row) {
      if (row._cb.checked) cuts.push(row._range);
    });
    return cuts;
  }

  function dbToY(db, height) {
    var fraction = (db - stPeak.dbLo) / (stPeak.dbHi - stPeak.dbLo);
    return height - Math.max(0, Math.min(1, fraction)) * height;
  }

  function yToDb(y, height) {
    return stPeak.dbLo + (1 - Math.max(0, Math.min(1, y / height))) * (stPeak.dbHi - stPeak.dbLo);
  }

  function computePeakBuckets(width) {
    var points = stPeak.combinedPoints;
    if (!points || !points.length || width <= 0) return [];
    var span = Math.max(1e-6, points[points.length - 1][0] - points[0][0]);
    var buckets = new Array(width).fill(-Infinity);
    points.forEach(function (point) {
      var index = Math.min(width - 1, Math.max(0, Math.floor((point[0] - points[0][0]) / span * width)));
      buckets[index] = Math.max(buckets[index], point[1]);
    });
    return buckets.map(function (value) { return value === -Infinity ? stPeak.dbLo : value; });
  }

  function redrawPeakWaveform() {
    var canvas = $("peak-waveform");
    if (!canvas || !stPeak.combinedPoints) return;
    var width = canvas.clientWidth || 400;
    var height = canvas.clientHeight || 140;
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    if (!stPeak.buckets || stPeak.bucketsWidth !== width) {
      stPeak.buckets = computePeakBuckets(width);
      stPeak.bucketsWidth = width;
    }
    var ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#1c1c1c";
    ctx.fillRect(0, 0, width, height);
    ctx.strokeStyle = "rgba(255,255,255,.08)";
    ctx.fillStyle = "rgba(255,255,255,.35)";
    ctx.font = "9px sans-serif";
    var firstMark = Math.ceil(stPeak.dbLo / 10) * 10;
    for (var mark = firstMark; mark <= stPeak.dbHi; mark += 10) {
      var gridY = Math.round(dbToY(mark, height)) + 0.5;
      ctx.beginPath(); ctx.moveTo(0, gridY); ctx.lineTo(width, gridY); ctx.stroke();
      ctx.fillText(mark + " дБ", 3, gridY - 2);
    }
    ctx.fillStyle = "#5c90fd";
    stPeak.buckets.forEach(function (value, index) {
      var y = dbToY(value, height);
      ctx.fillRect(index, y, 1, height - y);
    });
    var timeSpan = Math.max(1e-6, stPeak.tMax - stPeak.tMin);
    ctx.fillStyle = "rgba(224,133,133,.35)";
    stPeak.cuts.forEach(function (range) {
      var x = (range[0] - stPeak.tMin) / timeSpan * width;
      var right = (range[1] - stPeak.tMin) / timeSpan * width;
      ctx.fillRect(x, 0, Math.max(1, right - x), height);
    });
    var thresholdY = Math.round(dbToY(stPeak.thresholdDb, height)) + 0.5;
    ctx.strokeStyle = "#e08585";
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(0, thresholdY); ctx.lineTo(width, thresholdY); ctx.stroke();
  }

  function recomputePeakCuts(thresholdDb) {
    if (!stPeak.envelopes) return;
    var result = mods.peakAnalyze.threshold(stPeak.envelopes, thresholdDb,
      { mergeGapSec: stPeak.mergeGapSec });
    renderPeakRows(result.cuts);
    redrawPeakWaveform();
    setStatus($("status3"), result.cuts.length
      ? "Проверь список диапазонов перед резкой."
      : "Выше этого порога пиков нет — опусти линию.", result.cuts.length ? "ok" : "");
  }

  function setPeakThresholdFromY(clientY) {
    var canvas = $("peak-waveform");
    var rect = canvas.getBoundingClientRect();
    var threshold = Math.round(yToDb(clientY - rect.top, rect.height) * 10) / 10;
    stPeak.thresholdDb = threshold;
    $("peak-threshold").value = threshold;
    recomputePeakCuts(threshold);
  }

  var peakDragging = false;
  $("peak-waveform").addEventListener("mousedown", function (event) {
    peakDragging = true;
    setPeakThresholdFromY(event.clientY);
  });
  window.addEventListener("mousemove", function (event) {
    if (peakDragging) setPeakThresholdFromY(event.clientY);
  });
  window.addEventListener("mouseup", function () { peakDragging = false; });
  window.addEventListener("resize", function () {
    if (stPeak.combinedPoints) redrawPeakWaveform();
  });
  $("peak-threshold").addEventListener("input", function () {
    var value = parseFloat(this.value);
    if (!isFinite(value)) return;
    stPeak.thresholdDb = value > 0 ? -value : value;
    recomputePeakCuts(stPeak.thresholdDb);
  });
  $("peak-leftpad").addEventListener("input", function () {
    var value = parseFloat(this.value);
    if (!isFinite(value) || value < 0) return;
    stPeak.mergeGapSec = value;
    recomputePeakCuts(stPeak.thresholdDb);
  });

  $("btn-peak-find").addEventListener("click", function () {
    var button = $("btn-peak-find");
    var track = parseInt($("peak-track").value, 10) || 1;
    if (!st.hasSeq) {
      setStatus($("status3"), "Открой секвенцию в Premiere и переоткрой панель.", "err");
      return;
    }
    button.disabled = true;
    button.textContent = "Ищу…";
    setStatus($("status3"), "Читаю дорожку и анализирую звук. На длинном файле это может занять пару минут…");
    $("peak-threshold-block").hidden = true;
    $("peak-summary").hidden = true;
    $("btn-peak-cut").hidden = true;
    stPeak.envelopes = null;
    stPeak.combinedPoints = null;

    csi.getTrackClips(track, function (info) {
      button.disabled = false;
      button.textContent = "Найти пики";
      if (info.error) { setStatus($("status3"), info.error, "err"); return; }
      if (!info.hasTrack || !info.clips || !info.clips.length) {
        setStatus($("status3"), "На дорожке A" + track + " нет клипов.", "err");
        return;
      }
      var decoded;
      try {
        decoded = mods.peakAnalyze.decode(info.clips);
      } catch (error) {
        setStatus($("status3"), "Ошибка анализа: " + (error.message || error), "err");
        return;
      }
      var usable = decoded.clipEnvelopes && decoded.clipEnvelopes.filter(function (clip) { return !clip.error; });
      if (!usable || !usable.length) {
        setStatus($("status3"), decoded.error || "Не удалось декодировать звук.", "err");
        return;
      }

      stPeak.envelopes = decoded.clipEnvelopes;
      var loudest = usable.reduce(function (best, clip) {
        return clip.stats.maxDb > best.stats.maxDb ? clip : best;
      });
      $("peak-stats").textContent = "Шумовой пол " + loudest.stats.floorDb + " дБ · максимум " +
        loudest.stats.maxDb + " дБ" + (loudest.usedAudioStream ? " · поток " + loudest.usedAudioStream : "");
      var combined = [];
      usable.forEach(function (clip) {
        for (var i = 0; i < clip.dbs.length; i++) {
          combined.push([clip.clipStart + i * clip.windowSec, clip.dbs[i]]);
        }
      });
      stPeak.combinedPoints = combined;
      stPeak.tMin = combined[0][0];
      stPeak.tMax = combined[combined.length - 1][0];
      stPeak.dbLo = loudest.stats.floorDb - 5;
      stPeak.dbHi = loudest.stats.maxDb + 5;
      stPeak.buckets = null;
      stPeak.thresholdDb = decoded.suggestedThresholdDb;
      stPeak.mergeGapSec = parseFloat($("peak-leftpad").value);
      if (!isFinite(stPeak.mergeGapSec)) stPeak.mergeGapSec = mods.peakAnalyze.DEFAULTS.mergeGapSec;
      $("peak-leftpad").value = stPeak.mergeGapSec;
      $("peak-threshold").value = decoded.suggestedThresholdDb;
      $("peak-threshold-block").hidden = false;
      recomputePeakCuts(stPeak.thresholdDb);
    });
  });

  $("btn-peak-cut").addEventListener("click", function () {
    var cuts = collectPeakCuts();
    if (!st.hasSeq || !cuts.length) return;
    if (!window.confirm("Убедись, что секвенция исходная. Резка состоит из многих действий и не отменяется одной Ctrl+Z. Лучше сначала сделай копию секвенции.\n\nВырезать " + cuts.length + " диапазонов?")) return;
    var button = $("btn-peak-cut");
    button.disabled = true;
    button.textContent = "Режу…";
    setStatus($("status3"), "Идёт резка. Не трогай Premiere.");
    try {
      mods.runfiles.writeRunFiles(RUN_DIR, { cuts: cuts, flagged: [], notes: [], ann: [] });
    } catch (error) {
      setStatus($("status3"), "Ошибка подготовки:\n" + error.message, "err");
      button.disabled = false;
      button.textContent = "Порезать по пикам";
      return;
    }
    var arg = JSON.stringify(RUN_DIR.replace(/\\/g, "/"));
    csi.evalScript("afPeakCut(" + arg + ", " + st.fps + ")", function (result) {
      if (result && result.indexOf("OK:") === 0) {
        var count = result.split(":")[1];
        setStatus($("status3"), "Готово. Вырезано диапазонов: " + count + ". Проверь таймлайн.", "ok");
      } else {
        setStatus($("status3"), "Резка не выполнена: " + result, "err");
      }
      button.disabled = false;
      button.textContent = "Порезать по пикам";
    });
  });

  $("btn-goto-peaks").addEventListener("click", function () { goStep(3); });
  $("btn-back3").addEventListener("click", function () { goStep(1); });
})();
