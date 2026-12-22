// host/cut.jsx — ExtendScript-хост Auto Fish. Авто-загружается панелью
// (ScriptPath в manifest.xml). Вызывается из панели через evalScript:
//   afSeqInfo()               -> JSON {hasSeq, fps, name}
//   autoFishCut(runDir, fps)  -> резка + маркеры, вернёт "OK:вырезано:маркеров" или "ERROR: …"
// Выбор файлов — на стороне панели (<input type=file>), не здесь.

// ---------------------------------------------------------------------------

function afReadJSON(path) {
    var file = new File(path);
    if (!file.exists) return null;
    file.encoding = "UTF-8";
    file.open("r");
    var content = file.read();
    file.close();
    if (!content) return null;
    return eval("(" + content + ")");
}

function afSeqInfo() {
    try {
        var seq = app.project.activeSequence;
        if (!seq) return '{"hasSeq":false}';
        var fps = 25;
        try {
            // seq.timebase — тиков на кадр; 254016000000 тиков в секунде.
            // Отдаём полную точность (важно для snap на длинном таймлайне),
            // округление — только для показа в панели.
            var tb = parseFloat(seq.timebase);
            if (tb > 0) fps = 254016000000 / tb;
        } catch (e) {}
        return '{"hasSeq":true,"fps":' + fps + ',"name":' + toJSONString(seq.name) + "}";
    } catch (e) {
        return '{"hasSeq":false,"error":' + toJSONString(String(e)) + "}";
    }
}

function toJSONString(s) {
    s = String(s).replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/[\r\n]/g, " ");
    return '"' + s + '"';
}

function afClip(s, max) {
    s = String(s);
    return s.length > max ? s.substr(0, max - 1) + "…" : s;
}

// AutoDD works on a snapshot of the active timeline captured immediately
// before analysis. The Word workflow continues to use its original cut list.
var afAutoRun = null;

function afTimelineSignature(seq) {
    var parts = [app.project.path, seq.sequenceID, seq.timebase, seq.zeroPoint, seq.end];
    var collections = [seq.videoTracks, seq.audioTracks];
    for (var k = 0; k < collections.length; k++) {
        var tracks = collections[k];
        parts.push(tracks.numTracks);
        for (var i = 0; i < tracks.numTracks; i++) {
            var clips = tracks[i].clips;
            parts.push(tracks[i].id, clips.numItems);
            for (var j = 0; j < clips.numItems; j++) {
                var clip = clips[j];
                parts.push(clip.nodeId, clip.start.ticks, clip.end.ticks,
                    clip.inPoint.ticks, clip.outPoint.ticks,
                    clip.projectItem ? clip.projectItem.nodeId : "");
            }
        }
    }
    return parts.join("|");
}

function afExportTimelineXML(seq, path) {
    var file = new File(path);
    if (!file.parent.exists) throw new Error("Premiere не видит папку экспорта XML: " + file.parent.fsName);
    if (file.exists) throw new Error("Файл экспорта уже существует: " + file.fsName);
    var result = seq.exportAsFinalCutProXML(file.fsName, 1);
    // The exported file is what the analysis and verification stages consume.
    var exported = new File(file.fsName);
    if (!exported.exists || exported.length <= 0) {
        throw new Error("Premiere не записал " + file.name + " (результат экспорта: " + String(result) + ")");
    }
}

function afExportAutoSource(runDir) {
    afAutoRun = null;
    try {
        var seq = app.project.activeSequence;
        if (!seq) return "ERROR: нет активной секвенции";
        var signature = afTimelineSignature(seq);
        afExportTimelineXML(seq, runDir + "/source.xml");
        afAutoRun = { dir: runDir, signature: signature };
        return "OK:" + Number(seq.end) / 254016000000;
    } catch (e) {
        return "ERROR: " + e.toString();
    }
}

function afTrackApi(track, qeTrack, method) {
    if (track && typeof track[method] !== "undefined") return track;
    if (qeTrack && typeof qeTrack[method] !== "undefined") return qeTrack;
    throw new Error("Premiere не предоставляет настройку дорожки " + method);
}

function afApplyAutoRuba(runDir) {
    var targets = [];
    var seq = null;
    var oldIn = null;
    var oldOut = null;
    var count = 0;
    var pending = null;
    var attempted = false;
    try {
        seq = app.project.activeSequence;
        if (!seq || !afAutoRun || afAutoRun.dir !== runDir || afAutoRun.signature !== afTimelineSignature(seq)) {
            return "ERROR: секвенция изменилась после начала анализа. Запусти сборку заново.";
        }
        var plan = afReadJSON(runDir + "/af_frame_cuts.json");
        var ticks = Number(seq.timebase);
        var endFrame = Math.round(Number(seq.end) / ticks);
        if (!plan || !plan.cuts.length || !isFinite(endFrame) || Math.abs(plan.fps - 254016000000 / ticks) > 0.000001) {
            return "ERROR: кадровый план не подходит к активной секвенции";
        }
        var cuts = plan.cuts;
        var boundary = 0;
        for (var i = 0; i < cuts.length; i++) {
            var a = cuts[i][0], b = cuts[i][1];
            if (a % 1 || b % 1 || !(boundary <= a && a < b && b <= endFrame)) {
                return "ERROR: неверный диапазон кадров";
            }
            boundary = b;
        }

        app.enableQE();
        var qeSeq = qe.project.getActiveSequence();
        if (!qeSeq) return "ERROR: Premiere не предоставил активную секвенцию QE";
        var collections = [seq.videoTracks, seq.audioTracks];
        for (var k = 0; k < collections.length; k++) {
            var tracks = collections[k];
            for (i = 0; i < tracks.numTracks; i++) {
                var track = tracks[i];
                if (!track.clips.numItems) continue;
                var qeTrack = null;
                if (typeof track.isLocked === "undefined" || typeof track.isTargeted === "undefined" ||
                    typeof track.setTargeted === "undefined") {
                    qeTrack = k === 0 ? qeSeq.getVideoTrackAt(i) : qeSeq.getAudioTrackAt(i);
                }
                if (afTrackApi(track, qeTrack, "isLocked").isLocked()) {
                    return "ERROR: разблокируй дорожку " + (k === 0 ? "V" : "A") + (i + 1);
                }
                var reader = afTrackApi(track, qeTrack, "isTargeted");
                var setter = afTrackApi(track, qeTrack, "setTargeted");
                targets.push({ reader: reader, setter: setter, previous: !!reader.isTargeted() });
            }
        }
        for (i = 0; i < targets.length; i++) {
            if (!targets[i].previous) {
                targets[i].setter.setTargeted(true, true);
                targets[i].changed = true;
            }
            if (!targets[i].reader.isTargeted()) throw new Error("не удалось нацелить дорожку");
        }
        oldIn = seq.getInPoint();
        oldOut = seq.getOutPoint();
        afAutoRun = null;
        for (i = cuts.length - 1; i >= 0; i--) {
            pending = cuts[i];
            attempted = false;
            // Converting an exact frame to seconds can land just below its tick.
            // Keep the conversion on or just above it with a one-tick bias, far below an audio sample.
            seq.setInPoint((pending[0] * ticks + 1) / 254016000000);
            seq.setOutPoint((pending[1] * ticks + 1) / 254016000000);
            var actualIn = Math.round(Number(seq.getInPointAsTime().ticks) / ticks);
            var actualOut = Math.round(Number(seq.getOutPointAsTime().ticks) / ticks);
            if (actualIn !== pending[0] || actualOut !== pending[1]) {
                throw new Error("Premiere выставил In/Out " + actualIn + "–" + actualOut +
                    " вместо " + pending[0] + "–" + pending[1]);
            }
            attempted = true;
            qeSeq.extract();
            var expectedEnd = endFrame - (pending[1] - pending[0]);
            var actualEnd = Math.round(Number(seq.end) / ticks);
            if (actualEnd !== expectedEnd) {
                throw new Error("Extract на кадрах " + pending[0] + "–" + pending[1] +
                    " сократил линейку на " + (endFrame - actualEnd) + " кадр. Ожидалось " +
                    (endFrame - expectedEnd) + " кадр.");
            }
            endFrame = expectedEnd;
            count++;
            pending = null;
        }
        afExportTimelineXML(seq, runDir + "/applied.xml");
        return "OK:" + count;
    } catch (e) {
        var details = pending ? "Операция " + (count + 1) + ". " : "";
        if (count || attempted) {
            details += "По длительности прошли " + count + " операций. " +
                "Таймлайн мог измениться. Для повтора открой исходную копию. ";
            try {
                afExportTimelineXML(seq, runDir + "/partial.xml");
                details += "Состояние линейки записано в partial.xml. ";
            } catch (snapshotError) {
                details += "Сохранить partial.xml не удалось. " + snapshotError.toString() + ". ";
            }
        }
        return "ERROR: " + details + e.toString();
    } finally {
        for (var j = 0; j < targets.length; j++) {
            if (targets[j].changed) {
                try { targets[j].setter.setTargeted(targets[j].previous, true); } catch (ignored) {}
            }
        }
        if (seq && oldIn !== null && oldOut !== null) {
            try {
                var duration = Number(seq.end) / 254016000000;
                if (Number(oldIn) < 0 && typeof seq.clearInPoint === "function") seq.clearInPoint();
                else seq.setInPoint(Math.max(0, Math.min(Number(oldIn), duration)));
                if (Number(oldOut) < 0 && typeof seq.clearOutPoint === "function") seq.clearOutPoint();
                else seq.setOutPoint(Number(oldOut) < 0 ? duration : Math.min(Number(oldOut), duration));
            } catch (ignored) {}
        }
    }
}

// ---------------------------------------------------------------------------
// ВАЖНО: маркеры Premiere НЕ двигаются при ripple/extract. Поэтому:
//   1) сначала все extract()
//   2) потом маркеры — на позициях, которые панель УЖЕ пересчитала
//      (core/markers.js) под порезанную секвенцию.

function autoFishCut(runDir, fps) {
    try {
        if (runDir.charAt(runDir.length - 1) !== "/" &&
            runDir.charAt(runDir.length - 1) !== "\\") {
            runDir += "/";
        }

        var FPS = fps || 25;
        function snap(s) { return Math.round(s * FPS) / FPS; }

        app.enableQE();
        var seq = app.project.activeSequence;
        var qeSeq = qe.project.getActiveSequence();
        if (!seq || !qeSeq) return "ERROR: нет активной секвенции";

        // ---- 1. резка ----
        var cuts = afReadJSON(runDir + "af_cuts.json");
        if (!cuts || cuts.length === 0) return "ERROR: cut-лист пуст или не найден";

        cuts.sort(function (x, y) { return y[0] - x[0]; }); // с конца в начало
        var count = 0;
        for (var i = 0; i < cuts.length; i++) {
            seq.setInPoint(snap(cuts[i][0]));
            seq.setOutPoint(snap(cuts[i][1]));
            qeSeq.extract();
            count++;
        }

        // ---- 2. маркеры (позиции уже под порезанную секвенцию) ----
        var markersAdded = 0;

        var flagged = afReadJSON(runDir + "af_flagged.json") || [];
        for (var f = 0; f < flagged.length; f++) {
            var m = seq.markers.createMarker(snap(flagged[f].start));
            if (m) {
                m.name = afClip("ПРОВЕРИТЬ: " + flagged[f].red_text, 120);
                m.comments = flagged[f].block_tc + "\n" + flagged[f].speaker + "\n" + flagged[f].block_text;
                try { m.setColorByIndex(1); } catch (e) {}
                markersAdded++;
            }
        }

        var anns = afReadJSON(runDir + "af_annotations.json") || [];
        for (var a = 0; a < anns.length; a++) {
            var m2 = seq.markers.createMarker(snap(anns[a].start));
            if (m2) {
                m2.name = afClip("ПРОЧЕЕ: " + anns[a].text, 120);
                m2.comments = "Слово ЗАГЛАВНЫМИ внутри реплики";
                try { m2.setColorByIndex(3); } catch (e) {}
                markersAdded++;
            }
        }

        var notes = afReadJSON(runDir + "af_notes.json") || [];
        for (var nI = 0; nI < notes.length; nI++) {
            var m3 = seq.markers.createMarker(snap(notes[nI].start));
            if (m3) {
                m3.name = afClip("КОММЕНТАРИЙ: " + notes[nI].text, 120);
                m3.comments = notes[nI].text;
                try { m3.setColorByIndex(2); } catch (e) {}
                markersAdded++;
            }
        }

        return "OK:" + count + ":" + markersAdded;
    } catch (e) {
        return "ERROR: " + e.toString();
    }
}

var afPeakRun = null;

function afTrackClips(trackIndex1based) {
    try {
        var seq = app.project.activeSequence;
        if (!seq) return '{"hasTrack":false}';
        afPeakRun = { sequenceID: seq.sequenceID, signature: afTimelineSignature(seq) };
        var idx = Number(trackIndex1based) - 1;
        if (idx < 0 || idx >= seq.audioTracks.numTracks) {
            return '{"hasTrack":false,"error":' +
                toJSONString("Нет аудиодорожки номер " + trackIndex1based) + "}";
        }
        var track = seq.audioTracks[idx];
        var out = [];
        for (var i = 0; i < track.clips.numItems; i++) {
            var clip = track.clips[i];
            var mediaPath = "";
            try {
                if (clip.projectItem) mediaPath = clip.projectItem.getMediaPath();
            } catch (mediaPathError) {}
            out.push(
                '{"start":' + clip.start.seconds +
                ',"end":' + clip.end.seconds +
                ',"inPoint":' + clip.inPoint.seconds +
                ',"mediaPath":' + toJSONString(mediaPath) + "}"
            );
        }
        return '{"hasTrack":true,"clips":[' + out.join(",") + "]}";
    } catch (e) {
        return '{"hasTrack":false,"error":' + toJSONString(String(e)) + "}";
    }
}

function afPeakCut(runDir, fps) {
    try {
        var seq = app.project.activeSequence;
        if (!seq || !afPeakRun || seq.sequenceID !== afPeakRun.sequenceID ||
            afTimelineSignature(seq) !== afPeakRun.signature) {
            return "ERROR: секвенция изменилась после анализа. Найди пики заново.";
        }
        afPeakRun = null;
        return autoFishCut(runDir, fps);
    } catch (e) {
        afPeakRun = null;
        return "ERROR: " + e.toString();
    }
}
