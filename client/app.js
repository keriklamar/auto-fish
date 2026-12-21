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
    ["parseDocx", "parseTranscript", "analyze", "timecode", "runfiles", "markers"].forEach(function (n) {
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
    '(typeof afVerifyLayout === "function") ? "ok" : $.evalFile(' +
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
      return autoRuba.run({ engine: engine, json: selectedJson, xml: npath.join(runDir, "source.xml"),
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

    var docPath = st.docxPath, jsonPath = st.jsonPath;
    st.result = null;
    st.token = String(Date.now()) + "-" + String(Math.random());
    new Promise(function (resolve, reject) {
      csi.evalScript("afSnapshotWord(" + JSON.stringify(st.token) + ")", function (raw) {
        try {
          var info = JSON.parse(raw);
          st.hasSeq = !!info.hasSeq;
          if (!st.hasSeq || !(info.duration > 0)) throw new Error(info.error || "Открой секвенцию с материалом.");
          st.fps = clampFps(info.fps);
          st.duration = info.duration;
          st.name = info.name;
          $("seq-line").textContent = "Секвенция: " + info.name + " · " + st.fps.toFixed(2) + " fps";
          resolve();
        } catch (e) { reject(e); }
      });
    })
      .then(function () { return mods.parseDocx.parseDocxFile(docPath, st.fps); })
      .then(function (docxResult) {
        if (!docxResult.blocks.length) {
          throw new Error("Не найден текст сценария в Word.");
        }
        if (docPath !== st.docxPath || jsonPath !== st.jsonPath) throw new Error("Выбраны другие файлы. Повтори разбор.");
          var words = mods.parseTranscript.loadTranscriptFile(jsonPath);
          if (words.some(function (w) { return w.end > st.duration + 1 / st.fps; }))
            throw new Error("Слова выходят за конец линейки. Выгрузи свежий JSON активной секвенции.");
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
    ["n_blocks", "Реплик в JSON"],
    ["matched", "Полностью сопоставлено"],
    ["whole", "Целиком по соседним репликам"],
    ["aligned", "Сверено по контексту (включая частичные)"],
    ["removed", "Красных слов к удалению"],
    ["kept", "Слов под защитой"],
    ["n_full_red", "Полностью красных"],
    ["n_partial_matched", "С красными фрагментами"],
    ["n_partial_failed", "На проверку"],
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

    setStatus(status2, st.name + " · найдено " + r.stats.matched + " из " + r.stats.n_blocks +
      " реплик. " + (r.cuts.length ? "К удалению слов: " + r.stats.removed : "Нет подтверждённых вырезов.") +
      " На проверку: " + r.flagged.length + ".");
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
      btn.disabled = !st.result.cuts.length;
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
      (st.result.inferred.length ? "Будут удалены по контексту целиком (проверь текст):\n" +
        st.result.inferred.join("\n") + "\n\n" : "") +
      "Найдено " + st.result.stats.matched + " из " + st.result.stats.n_blocks +
      " реплик. На проверку: " + st.result.flagged.length + ".\n" +
      "Активная секвенция «" + st.name + "». После перемещения материала нужен свежий JSON.\n" +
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
    csi.evalScript("autoFishCut(" + arg + ", " + st.fps + ", " + JSON.stringify(st.token) + ")", function (res) {
      if (res && res.indexOf("OK:") === 0) {
        var p = res.split(":");
        var review = st.result.flagged.length;
        var limited = Number(p[4]);
        setStatus(status2, "Стыки проверены. Клипов: " + p[3] + ". Вырезов: " + p[1] +
          ". Маркеров: " + p[2] + "." + (limited ? " Только позиции на линейке: " + limited + "." : "") +
          (review ? " Проверь спорные места по тексту: " + review + "." : " Расхождений с планом нет."), review || limited ? "" : "ok");
        btn.disabled = false;
        btn.textContent = "В начало";
        btn.onclick = function () {
          st.result = null;
          setStatus(status2, "");
          goStep(1);
        };
      } else {
        setStatus(status2, "Ошибка резки или проверки: " + res, "err");
        btn.disabled = false;
        btn.textContent = "Порезать секвенцию";
      }
    });
  }
})();
