export function reportFrame(title) {
    const frame = document.createElement("iframe");
    frame.className = "report-frame";
    frame.title = title;
    frame.setAttribute("sandbox", "");
    frame.referrerPolicy = "no-referrer";
    return frame;
}

export function showEdition(frame, kind, key, revision) {
    const url = "msgx://report/" + kind + "/id-" + encodeURIComponent(key) + "?r=" + encodeURIComponent(revision);
    if (frame.getAttribute("src") !== url) frame.src = url;
}
