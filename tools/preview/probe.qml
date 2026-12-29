// Offscreen state probe: loads a UI component against a backend snapshot, evaluates JS
// expressions against the live item and prints the results, so a test can assert what the
// widget WOULD show (subtitle, strip, empty-state message, tab flags) without comparing pixels.
//
//   QML_XHR_ALLOW_FILE_READ=1 QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software \
//   qml6 tools/preview/probe.qml -- snapshot=/abs/snap.json provider=grok \
//        'expr=["item.updatedText()", "item.degradedText()"]'
//
// Arguments (key=value after `--`, as in screenshot.qml):
//   snapshot=<abs path>  backend snapshot JSON (required)
//   component=<name>     FullRepresentation (default) | CompactRepresentation
//   provider=<key>       selected provider tab           (default claude)
//   loading=<0|1>        the widget's `loading` flag     (default 0)
//   live=<0|1>           the widget's `liveLoaded` flag  (default 1)
//   hostExpanded=<0|1>   the widget's `hostExpanded` flag (default 1)
//   lastError=<text>     the widget's `lastError`
//   expr=<json array>    JS expressions; `item` is the loaded component
//
// Prints one line, `PROBE <json array of results>`, and exits 0 (3 when a load or an
// expression fails).

import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import org.kde.plasma.core as PlasmaCore

Window {
    id: probe

    function argValue(key, fallback) {
        const args = Qt.application.arguments;
        for (let i = 1; i < args.length; ++i) {
            const prefix = key + "=";
            if (args[i].indexOf(prefix) === 0)
                return args[i].slice(prefix.length);
        }
        return fallback;
    }

    readonly property string serverUrl: argValue("server", "")
    readonly property string componentName: argValue("component", "FullRepresentation")
    property var currentJob: null
    readonly property string repoRoot: {
        let here = String(Qt.resolvedUrl("."));
        if (here.charAt(here.length - 1) === "/")
            here = here.slice(0, -1);
        return here.replace(/\/[^/]+\/[^/]+$/, "");
    }

    width: 380
    height: 620
    visible: true

    function fail(message) {
        if (probe.serverUrl.length > 0 && probe.currentJob) {
            postResult({ ok: false, error: message });
            return;
        }
        console.error("probe: " + message);
        Qt.exit(3);
    }

    function jobFlag(key, fallback) {
        if (probe.serverUrl.length > 0 && probe.currentJob) {
            const flags = probe.currentJob.flags || ({});
            if (flags[key] !== undefined)
                return String(flags[key]);
            if (probe.currentJob[key] !== undefined)
                return String(probe.currentJob[key]);
            return fallback;
        }
        return argValue(key, fallback);
    }

    function postResult(payload) {
        const jobId = probe.currentJob ? probe.currentJob.id : 0;
        let body;
        try {
            body = JSON.stringify(Object.assign({ id: jobId }, payload));
        } catch (e) {
            body = JSON.stringify({ id: jobId, ok: false, error: "expression failed: result not JSON-serializable: " + e });
        }
        console.log("PROBE_DONE " + jobId);
        const req = new XMLHttpRequest();
        req.open("POST", probe.serverUrl + "/result", true);
        req.setRequestHeader("Content-Type", "application/json");
        req.onreadystatechange = function() {
            if (req.readyState === XMLHttpRequest.DONE)
                probe.pollNext();
        };
        req.send(body);
    }

    function pollNext() {
        const req = new XMLHttpRequest();
        req.open("GET", probe.serverUrl + "/next", true);
        req.onreadystatechange = function() {
            if (req.readyState !== XMLHttpRequest.DONE)
                return;
            if (req.status !== 200 || !req.responseText) {
                Qt.exit(0);
                return;
            }
            let job;
            try {
                job = JSON.parse(req.responseText);
            } catch (e) {
                Qt.exit(3);
                return;
            }
            if (job.quit) {
                Qt.exit(0);
                return;
            }
            probe.currentJob = job;
            const comp = job.component || "FullRepresentation";
            const url = repoRoot + "/io.github.dlansama.tallybar/contents/ui/" + comp + ".qml";
            // Drop the prior component instance before loading the next job so state never bleeds.
            loader.source = "";
            nextLoad.url = url;
            nextLoad.start();
        };
        req.send();
    }

    // A Plasma window brings up KLocalizedContext, which defines `i18n()` for the engine;
    // CompactRepresentation has no flyout of its own to do it.
    PlasmaCore.PopupPlasmaWindow { visible: false }

    Loader {
        id: loader
        anchors.fill: parent
        onStatusChanged: {
            if (status === Loader.Error) {
                const comp = (probe.currentJob && probe.currentJob.component) || probe.componentName;
                probe.fail("failed to load " + comp + ".qml");
            }
        }
        onLoaded: {
            let snapObj = null;
            if (probe.serverUrl.length > 0 && probe.currentJob && probe.currentJob.snapshotData !== undefined) {
                snapObj = probe.currentJob.snapshotData;
            } else {
                const req = new XMLHttpRequest();
                req.open("GET", "file://" + probe.jobFlag("snapshot", ""), false);
                req.send(null);
                if (!req.responseText) {
                    probe.fail("could not read the snapshot");
                    return;
                }
                snapObj = JSON.parse(req.responseText);
            }
            item.telemetry = snapObj;
            item.selectedProvider = probe.jobFlag("provider", "claude");
            if ("loading" in item)
                item.loading = probe.jobFlag("loading", "0") === "1";
            if ("liveLoaded" in item)
                item.liveLoaded = probe.jobFlag("live", "1") === "1";
            if ("lastError" in item)
                item.lastError = probe.jobFlag("lastError", "");
            if ("hostExpanded" in item)
                item.hostExpanded = probe.jobFlag("hostExpanded", "1") === "1";
            if ("screenGeometry" in item)
                item.screenGeometry = Qt.rect(0, 0, 1920, 1080);
            settle.interval = (probe.currentJob && probe.currentJob.settleMs !== undefined)
                ? probe.currentJob.settleMs : 400;
            settle.restart();
        }
    }

    // Loads the next job once the prior instance's deferred deletes have run.
    Timer {
        id: nextLoad
        property string url: ""
        interval: 30
        onTriggered: loader.setSource(nextLoad.url)
    }

    // Bindings and Repeater delegates settle before the expressions run.
    Timer {
        id: settle
        interval: 400
        onTriggered: {
            const out = [];
            try {
                const exprs = (probe.serverUrl.length > 0 && probe.currentJob)
                    ? (probe.currentJob.expr || [])
                    : JSON.parse(probe.argValue("expr", "[]"));
                const evalExpr = function(item, __expr) { return eval("(" + __expr + ")"); };
                for (let i = 0; i < exprs.length; ++i)
                    out.push(evalExpr(loader.item, exprs[i]));
            } catch (e) {
                probe.fail("expression failed: " + e);
                return;
            }
            if (probe.serverUrl.length > 0) {
                probe.postResult({ ok: true, result: out });
                return;
            }
            console.log("PROBE " + JSON.stringify(out));
            Qt.exit(0);
        }
    }

    Component.onCompleted: {
        if (probe.serverUrl.length > 0)
            probe.pollNext();
        else
            loader.setSource(repoRoot + "/io.github.dlansama.tallybar/contents/ui/" + componentName + ".qml");
    }
}
