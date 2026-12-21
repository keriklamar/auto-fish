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

// Independent snapshots prevent cross-applying the two kinds of plan.
var afWordRun = null;
function afSnapshotWord(token) {
    afWordRun = null;
    try {
        var seq = app.project.activeSequence;
        if (!seq) return '{"hasSeq":false}';
        afWordRun = {token:token, signature:afTimelineSignature(seq)};
        return afSeqInfo().slice(0,-1) + ',"duration":' + Number(seq.end)/254016000000 + '}';
    } catch (e) { return '{"hasSeq":false,"error":' + toJSONString(String(e)) + '}'; }
}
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
    return afApplyFrames(runDir, null);
}

// Predict the surviving pieces of each original clip under ripple extracts.
// Compare their timeline and source positions against Premiere, not just seq.end.
function afTrackLayout(seq, ticks, cuts) {
    var sets = [seq.videoTracks, seq.audioTracks], layout = [];
    function frame(t) { return Math.round(Number(t.ticks) / ticks); }
    function piece(list, id, left, right, removed, offset) {
        if (right <= left) return;
        list.push([id, left - removed, right - removed, offset === null ? null : left + offset]);
    }
    for (var k = 0; k < sets.length; k++) {
        for (var i = 0; i < sets[k].numTracks; i++) {
            var clips = sets[k][i].clips, list = [], removed = 0, cursor = 0;
            layout.push({name:(k ? "A" : "V") + (i+1), pieces:list});
            for (var j = 0; j < clips.numItems; j++) {
                var clip = clips[j], start = frame(clip.start), end = frame(clip.end);
                var id = clip.projectItem ? String(clip.projectItem.nodeId) : "";
                var src = frame(clip.inPoint);
                var normal = frame(clip.outPoint)-src === end-start &&
                    !(typeof clip.isSpeedReversed === "function" && clip.isSpeedReversed());
                var offset = normal ? src-start : null;
                while (cursor < cuts.length && cuts[cursor][1] <= start) {
                    removed += cuts[cursor][1]-cuts[cursor][0];
                    cursor++;
                }
                var shift = removed, left = start;
                for (var r = cursor; r < cuts.length && cuts[r][0] < end; r++) {
                    piece(list,id,left,cuts[r][0],shift,offset);
                    left = cuts[r][1];
                    shift += cuts[r][1]-cuts[r][0];
                }
                piece(list,id,left,end,shift,offset);
            }
        }
    }
    return layout;
}

function afVerifyLayout(expected, actual) {
    if (expected.length !== actual.length) throw new Error("После резки изменилось число дорожек.");
    var checked = 0, limited = 0;
    for (var i=0; i<expected.length; i++) {
        var track=expected[i], before=track.pieces, after=actual[i].pieces;
        if (before.length !== after.length)
            throw new Error(track.name + ": ожидалось клипов " + before.length + ", получено " + after.length);
        for (var j=0; j<before.length; j++) {
            var a=before[j], b=after[j];
            if (a[0] !== b[0] || a[1] !== b[1] || a[2] !== b[2] ||
                (a[3] !== null && a[3] !== b[3]))
                throw new Error(track.name + ", клип " + (j+1) + ": ожидалось " +
                    a.join("/") + ", получено " + b.join("/") + " (ID/начало/конец/вход).");
            if (a[3] === null) limited++;
            checked++;
        }
    }
    return [checked,limited];
}

function afApplyFrames(runDir, wordPlan) {
    var targets = [];
    var seq = null;
    var oldIn = null;
    var oldOut = null;
    var count = 0;
    var pending = null;
    var attempted = false;
    try {
        seq = app.project.activeSequence;
        var snapshot = wordPlan ? afWordRun : afAutoRun;
        if (!seq || !snapshot || (wordPlan ? snapshot.token !== wordPlan.token : snapshot.dir !== runDir) ||
            snapshot.signature !== afTimelineSignature(seq)) {
            return "ERROR: секвенция изменилась после начала анализа. Запусти сборку заново.";
        }
        var plan = wordPlan || afReadJSON(runDir + "/af_frame_cuts.json");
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
        var predicted = wordPlan ? afTrackLayout(seq,ticks,cuts) : null;
        if (wordPlan) afWordRun = null;
        else afAutoRun = null;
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
        if (wordPlan) {
            var verification = afVerifyLayout(predicted,afTrackLayout(seq,ticks,[]));
            return "OK:" + count + ":" + verification.join(":");
        }
        afExportTimelineXML(seq, runDir + "/applied.xml");
        return "OK:" + count;
    } catch (e) {
        var details = pending ? "Операция " + (count + 1) + ". " : "";
        if (count || attempted) {
            details += "По длительности прошли " + count + " операций. " +
                "Таймлайн мог измениться. Для повтора открой исходную копию. ";
            if (!wordPlan) try {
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

function autoFishCut(runDir, fps, token) {
    try {
        if (runDir.charAt(runDir.length - 1) !== "/" &&
            runDir.charAt(runDir.length - 1) !== "\\") {
            runDir += "/";
        }
        var FPS = fps || 25;
        function snap(s) { return Math.round(s * FPS) / FPS; }

        var seq = app.project.activeSequence;
        var cuts = afReadJSON(runDir + "af_cuts.json");
        if (!cuts || !cuts.length) return "ERROR: нет диапазонов для удаления";
        var frames = [];
        for (var i = 0; i < cuts.length; i++) {
            frames.push([Math.round(cuts[i][0] * FPS), Math.round(cuts[i][1] * FPS)]);
        }
        var result = afApplyFrames(runDir, {token:token, fps:FPS, cuts:frames});
        if (result.indexOf("OK:") !== 0) return result;
        var count = frames.length;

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

        return "OK:" + count + ":" + markersAdded + ":" + result.split(":").slice(2).join(":");
    } catch (e) {
        return "ERROR: " + e.toString();
    }
}
