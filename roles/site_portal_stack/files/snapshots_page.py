"""Operations > NetApp snapshots, drawn from the portal's report database read."""
from html import escape


def page_body(base, statics):
    return (
        '<div id="snapshots" class="ok-root" data-base="{base}">'
        '<header class="sn-heading"><div><small>Operations</small><h1>NetApp snapshots</h1>'
        '<p id="sn-read-at" role="status">Reading snapshot inventory…</p></div><div id="sn-share"></div></header>'
        '<div id="sn-tiles" class="ok-tiles"></div>'
        '<div class="sn-insights"><section class="ok-card"><h2>Age distribution</h2>'
        '<p class="sn-hint">Click a bar to show those snapshots and their total</p>'
        '<div id="sn-chart"></div><div id="sn-band" hidden></div></section>'
        '<section class="ok-card"><h2>Cluster reads</h2><div id="sn-reads"></div></section></div>'
        '<h2>Snapshot inventory</h2>'
        '<div class="sn-filters"><select class="ok-chip" id="sn-cluster" aria-label="Cluster"></select>'
        '<select class="ok-chip" id="sn-svm" aria-label="SVM"></select>'
        '<input type="search" class="ok-search" id="sn-volume" aria-label="Filter by volume" placeholder="Filter by volume">'
        '<label><input type="checkbox" id="sn-old"> <span id="sn-floor">30 days or older</span></label><button type="button" class="ok-btn" id="sn-all" hidden></button><span id="sn-count"></span></div>'
        '<div class="sn-layout"><div id="sn-register" class="ok-card"></div>'
        '<aside id="sn-plan" class="ok-card"><h2>Reclaim plan</h2><div id="sn-selection"></div>'
        '<p id="sn-job" role="status"></p><div id="sn-results"></div></aside></div></div>'
        '<noscript><p class="note warn">Enable scripts to view NetApp snapshots.</p></noscript>'
        '<script src="{base}static/ops-kit.js?v={kit}" defer></script>'
        '<script src="{base}static/snapshots.js?v={script}" defer></script>'
    ).format(base=escape(base, quote=True), kit=escape(statics.get("ops-kit.js", ""), quote=True),
             script=escape(statics.get("snapshots.js", ""), quote=True))


def page_head(base, statics):
    return "".join('<link rel="stylesheet" href="%sstatic/%s?v=%s">' % (
        escape(base, quote=True), name, escape(statics.get(name, ""), quote=True))
        for name in ("ops-kit.css", "snapshots.css"))
