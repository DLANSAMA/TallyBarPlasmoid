import QtQuick

QtObject {
    id: coordinator

    property var _tooltips: []

    function registerTooltip(tip) {
        if (tip && coordinator._tooltips.indexOf(tip) < 0)
            coordinator._tooltips.push(tip);
    }

    function unregisterTooltip(tip) {
        const idx = coordinator._tooltips.indexOf(tip);
        if (idx >= 0)
            coordinator._tooltips.splice(idx, 1);
    }

    function dismissActiveTooltips() {
        let dismissedAny = false;
        const list = coordinator._tooltips.slice();
        for (let i = 0; i < list.length; ++i) {
            const tip = list[i];
            if (tip && (tip.visible || tip.shouldShow)) {
                tip.dismiss();
                dismissedAny = true;
            }
        }
        return dismissedAny;
    }
}
