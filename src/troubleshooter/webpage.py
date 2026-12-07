"""The web page's own files, kept as text in a .py file so an update is .py files only.

Nothing is loaded from anywhere else: no fonts, scripts or styles from the internet. The script puts
text on the page as text, never as markup, so nothing a log or a model says can run in the browser.

Five views: Map (every host and cluster; the first page), Trace (the chat, drawn as a trail from symptom
to fix), What changed (one lane per host and cluster), Wall (the Map made big for a TV) and Library.
"""

INDEX = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tracer</title>
<link rel="stylesheet" href="/app.css">
</head>
<body>
<main id="login" hidden>
  <form id="login-form" class="term login">
    <div class="term-head">
      <span class="brand">TRACER</span>
      <span class="dot">sign in</span>
    </div>
    <div class="login-body">
      <div class="ask-line"><label for="login-user">name&gt;</label><input id="login-user" autocomplete="username" required></div>
      <div class="ask-line"><label for="login-password">password&gt;</label><input id="login-password" type="password" autocomplete="current-password" required></div>
      <p id="login-error" class="error" role="alert"></p>
    </div>
    <div class="term-status">
      <span class="st-state"><i></i><b>not signed in</b></span>
      <span class="grow"></span>
      <button class="primary" type="submit">Sign in</button>
    </div>
  </form>
</main>

<div id="app" hidden>
  <header class="top">
    <span class="brand">TRACER</span>
    <span class="trail-mark small" aria-hidden="true"><i></i><b></b><i></i><b></b><i></i></span>
    <nav aria-label="Sections">
      <button type="button" data-view="map"><svg class="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M3 5l5-2 4 2 5-2v12l-5 2-4-2-5 2z M8 3v12 M12 5v12"/></svg><span class="lbl">Map</span> <span id="map-count" class="count" hidden></span></button>
      <button type="button" data-view="trace"><svg class="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="4" cy="15" r="2"/><circle cx="16" cy="5" r="2"/><path d="M6 15h4a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h5"/></svg><span class="lbl">Trace</span> <span id="trace-live" class="live" hidden title="Traces running now"><i></i><b></b></span></button>
      <button type="button" data-view="changes"><svg class="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="M10 6v4l3 2"/></svg><span class="lbl long">What changed</span><span class="lbl short">Changes</span></button>
      <button type="button" data-view="library"><svg class="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M4 3h4v14H4z M9 3h4v14H9z M14 4l3 1-2 12-3-1"/></svg><span class="lbl">Library</span></button>
    </nav>
    <span class="grow"></span>
    <button type="button" id="status-pill" class="pill" title="Go to the Map"></button>
    <span id="top-login" class="small checked-note late" hidden></span>
    <span id="top-checked" class="muted small checked-note"></span>
    <button type="button" id="wall-open" class="wallbtn" title="Show the wall screen: big, look-only, for a TV"><svg class="ic" viewBox="0 0 20 20" aria-hidden="true"><rect x="2" y="3" width="16" height="11" rx="1.5"/><path d="M7 17h6 M10 14v3"/></svg>Wall</button>
    <span id="who" class="chip mono"></span>
    <button type="button" id="sign-out">Sign out</button>
  </header>

  <!-- ===== Trace ===== -->
  <section id="view-trace" class="view">
    <div id="trace-auto" class="card auto-note" hidden>
      <span>Tracer started this trace by itself when the watch found the problem. Everyone can read it and ask more.</span>
      <span class="grow"></span>
      <button type="button" id="back-mine">Back to my trace</button>
    </div>
    <div class="term">
      <div class="term-head">
        <span id="trace-sub">new trace</span>
        <label id="host-pick" hidden>host <select id="host"></select></label>
        <label id="context-pick" hidden>context <select id="context"></select></label>
        <span class="only" id="only-note">this page looks only</span>
        <span class="grow"></span>
        <button type="button" id="fixes" class="cmd" title="The fixes made so far: who approved each, how it ended, and putting one back">/fixes</button>
        <button type="button" id="new" class="cmd" title="Forget this conversation and start again">/new</button>
        <button type="button" id="report" class="cmd" title="Write this trace up as an incident report">/report</button>
        <button type="button" id="case" class="cmd" title="Save this problem and its fix for later traces">/case</button>
      </div>
      <div id="talk" class="term-body" aria-live="polite"></div>
      <form id="ask-form" class="term-ask">
        <label for="question" class="you">you&gt;</label>
        <textarea id="question" rows="1" placeholder="ask about a problem, or add what you know (Enter sends)"></textarea>
        <button class="primary" type="submit" id="ask">Ask</button>
      </form>
      <div class="term-status" role="status">
        <span id="st-state" class="st-state"><i></i><b>ready</b></span>
        <span id="st-turn"></span>
        <span id="st-bar" class="st-bar" aria-hidden="true"></span>
        <span id="st-time"></span>
        <span class="grow"></span>
        <span id="st-hint" hidden>click a step to see its output</span>
        <button type="button" id="stop" hidden>Stop</button>
      </div>
    </div>
  </section>

  <!-- ===== Map ===== -->
  <section id="view-map" class="view full" hidden>
    <div class="term">
      <div class="term-head">
        <span>map</span>
        <span id="map-sum" class="dot"></span>
        <span class="grow"></span>
        <span class="legend">
          <span><i class="sq running"></i>running</span>
          <span><i class="sq restarting"></i>restarting or unhealthy</span>
          <span><i class="sq exited"></i>stopped</span>
        </span>
      </div>
      <div class="term-split">
        <div class="pane-main lanes">
          <div class="lane" role="group" aria-label="Hosts">
            <h2 class="lane-head"><b>hosts</b><span id="host-sum"></span></h2>
            <div id="hostcards" class="rows"></div>
          </div>
          <div id="cluster-block" class="lane kube" role="group" aria-label="Kubernetes" hidden>
            <h2 class="lane-head"><b>kubernetes</b><span id="kube-sum"></span></h2>
            <div id="clusters" class="rows"></div>
          </div>
        </div>
        <aside id="map-side" class="pane-side" aria-label="Details">
          <div id="problems-pane">
            <h2 class="sect">open problems <b id="problem-count" class="warn"></b></h2>
            <div id="problems" class="probs"></div>
          </div>
          <div id="container-pane" hidden>
            <div class="pane-head"><h2 id="ct-name"></h2><span id="ct-where"></span><span class="grow"></span>
              <button type="button" id="ct-close" class="cmd">/back-to-problems</button></div>
            <p id="ct-status"></p>
            <dl class="facts">
              <dt>image</dt><dd id="ct-image"></dd>
              <dt>restarts</dt><dd id="ct-restarts"></dd>
              <dt>started</dt><dd id="ct-started"></dd>
            </dl>
            <h3 class="sect">changed in the last day</h3>
            <div id="ct-changes"></div>
            <div class="sect logtools"><h3>last log lines</h3><span class="grow"></span>
              <button type="button" id="ct-errors" class="cmd" aria-pressed="false" title="Only errors and warnings, with the lines under them">/errors-only</button>
              <button type="button" id="ct-wrap" class="cmd" aria-pressed="true" title="Wrap long lines; off keeps one row per line">/wrap</button></div>
            <div id="ct-logs" class="logs" role="log" aria-label="Log lines"></div>
            <div class="pane-acts"><button type="button" id="ct-trace" class="cmd" title="Starts a trace about this container on its host">/trace-this</button></div>
          </div>
          <div id="host-pane" hidden>
            <div class="pane-head"><h2><span id="hp-name"></span> <span id="hp-count" class="warn"></span></h2><span id="hp-where"></span><span class="grow"></span>
              <button type="button" id="hp-close" class="cmd">/back-to-problems</button></div>
            <p id="hp-sub" class="muted"></p>
            <div class="ask-line"><label for="hp-find">find&gt;</label><input id="hp-find" type="search" placeholder="name, image or state"></div>
            <div id="hp-list" class="hplist"></div>
            <p class="muted small">Select a container for its log lines and what changed. The list is read again every 10 s while it is open.</p>
          </div>
          <div id="space-pane" hidden>
            <div class="pane-head"><h2><span id="sp-name"></span> <span id="sp-count" class="warn"></span></h2><span id="sp-where"></span><span class="grow"></span>
              <button type="button" id="sp-close" class="cmd">/back-to-problems</button></div>
            <p id="sp-sub" class="muted"></p>
            <div id="sp-list"></div>
            <p class="muted small">Select a pod to see its log lines. The list is read again every minute while it is open.</p>
          </div>
          <div id="pod-pane" hidden>
            <div class="pane-head"><h2 id="pd-name"></h2><span id="pd-where"></span><span class="grow"></span>
              <button type="button" id="pd-back" class="cmd">/back</button></div>
            <p id="pd-status"></p>
            <dl class="facts">
              <dt>image</dt><dd id="pd-image"></dd>
              <dt>node</dt><dd id="pd-node"></dd>
              <dt>started</dt><dd id="pd-started"></dd>
              <dt>restarts</dt><dd id="pd-restarts"></dd>
            </dl>
            <div class="sect logtools"><h3>log lines</h3>
              <button type="button" id="pd-now" class="cmd" aria-pressed="true" title="The log of the container running now">/logs</button>
              <button type="button" id="pd-prev" class="cmd" aria-pressed="false" title="The log of the run before the last restart: where a crash usually shows">/previous-run</button>
              <span class="grow"></span>
              <button type="button" id="pd-errors" class="cmd" aria-pressed="false" title="Only errors and warnings, with the lines under them">/errors-only</button>
              <button type="button" id="pd-wrap" class="cmd" aria-pressed="true" title="Wrap long lines; off keeps one row per line">/wrap</button></div>
            <div id="pd-logs" class="logs" role="log" aria-label="Pod log lines"></div>
            <div class="pane-acts"><button type="button" id="pd-trace" class="cmd">/trace-this</button><span id="pd-trace-note" class="muted small"></span></div>
          </div>
        </aside>
      </div>
      <div class="term-status" role="status">
        <span id="map-state" class="st-state"><i></i><b>loading</b></span>
        <span id="map-checked"></span>
        <span id="map-when"></span>
        <span class="grow"></span>
        <span class="hint">select a square, a host's name or a namespace</span>
      </div>
    </div>
  </section>

  <!-- ===== What changed ===== -->
  <section id="view-changes" class="view full" hidden>
    <div class="term">
      <div class="term-head">
        <span>what changed</span>
        <span id="changes-span" class="dot"></span>
        <label for="changes-find">find&gt;</label><input id="changes-find" type="search" placeholder="name or word">
        <span class="grow"></span>
        <div class="seg" role="group" aria-label="Period">
          <button type="button" class="cmd" data-hours="1">/1h</button>
          <button type="button" class="cmd" data-hours="6">/6h</button>
          <button type="button" class="cmd" data-hours="24">/24h</button>
          <button type="button" class="cmd" data-hours="168">/7d</button>
        </div>
      </div>
      <div class="term-body changes-body">
        <div class="river-box">
          <div id="river" class="river"></div>
          <div class="legend">
            <span><i class="mk change"></i>a change</span>
            <span><i class="mk problem"></i>a problem starts</span>
            <span><i class="mk cleared"></i>ok again</span>
            <span><i class="mk traced"></i>auto-trace done</span>
            <span><i class="joint-key"></i>change, then problem</span>
            <span><i class="gap"></i>not recording</span>
          </div>
        </div>
        <div id="changes" class="lines"></div>
      </div>
      <div class="term-status" role="status">
        <span id="picked-state" class="st-state"><i></i><b id="picked-count">none picked</b></span>
        <span id="changes-note"></span>
        <span class="hint">pick lines to trace them together</span>
        <span class="grow"></span>
        <span id="picked-bar" hidden>
          <button type="button" id="picked-trace" class="primary">Trace these</button>
          <button type="button" id="picked-clear">Clear</button>
        </span>
      </div>
    </div>
  </section>

  <!-- ===== Wall screen ===== -->
  <section id="view-wall" class="wall" hidden>
    <div class="term">
      <div class="term-head">
        <span class="brand">TRACER</span>
        <span class="dot">wall screen</span>
        <span class="dot">look only</span>
        <span class="grow"></span>
        <span id="wall-checked"></span>
      </div>
      <div class="wallstate">
        <div id="wall-state" class="state" role="status"><span class="ring" aria-hidden="true"></span><span id="wall-words">Loading…</span></div>
        <span class="grow"></span>
        <b id="wall-clock" class="clock">--:--</b>
      </div>
      <div class="term-split">
        <div class="pane-main">
          <div id="wall-k8s-block"><h2 class="sect">kubernetes</h2><div id="wall-k8s" class="wrows"></div><p id="wall-k8s-more" class="muted"></p></div>
          <div><h2 class="sect">hosts</h2><div id="wall-hosts" class="wrows"></div></div>
        </div>
        <div class="pane-side">
          <h2 class="sect">needs a look</h2><div id="wall-need" class="need"></div>
          <h2 class="sect">last hour</h2><div id="wall-recent" class="recent"></div>
        </div>
      </div>
      <div class="term-status"><span>refreshed every 10 s</span><span class="grow"></span><span>Esc or a mouse move shows the menu</span></div>
    </div>
  </section>

  <!-- ===== Library ===== -->
  <section id="view-library" class="view full" hidden>
    <div class="term">
      <div class="term-head">
        <span>library</span>
        <span class="sep" aria-hidden="true">&middot;</span>
        <div class="seg" role="group" aria-label="Kind">
          <button type="button" class="cmd" data-kind="cases">/cases</button>
          <button type="button" class="cmd" data-kind="runbooks">/runbooks</button>
          <button type="button" class="cmd" data-kind="reports">/reports</button>
        </div>
        <span class="grow"></span>
        <label for="library-find">find&gt;</label><input id="library-find" type="search" placeholder="error text or app">
      </div>
      <div class="term-split">
        <div class="pane-list"><div id="library-list" class="lines"></div></div>
        <article class="pane-doc">
          <h2 id="doc-title">Select an item</h2>
          <div id="doc" class="doc"></div>
        </article>
      </div>
      <div class="term-status" role="status">
        <span id="doc-state" class="st-state"><i></i><b>nothing open</b></span>
        <span id="doc-note"></span>
        <span class="grow"></span>
        <button type="button" id="doc-edit" hidden>Edit</button>
        <button type="button" id="doc-delete" class="danger" hidden>Delete</button>
      </div>
    </div>
  </section>
</div>

<div id="dialog" class="veil" hidden>
  <div class="card dialog" role="dialog" aria-modal="true" aria-labelledby="dialog-title">
    <h2 id="dialog-title"></h2>
    <p id="dialog-text"></p>
    <div id="dialog-body" hidden></div>
    <textarea id="dialog-input" rows="14" hidden aria-label="Text"></textarea>
    <div id="dialog-buttons" class="row end"></div>
  </div>
</div>
<script src="/app.js"></script>
</body>
</html>
'''

CSS = r'''
:root{color-scheme:dark;--ground:#0b0f14;--top:#0e131a;--panel:#121821;--deep:#0a0e13;--line:#1e2733;--line2:#2a3442;
--text:#e6edf5;--muted:#9aa7b6;--cyan:#33e1ff;--cyan2:#2fb4ff;--blue:#3d7bff;--blue-text:#9cc0ff;--cyan-text:#7fe9ff;
--ink:#06202a;--warn:#ffb547;--warn-text:#ffcf8a;--warn-ground:#2a2113;--ok:#4fd1a5;--bad:#ffb3a7;--run:#1c5a4a;
--host-text:#9cc0ff;--host-ground:#0f1a30;--host-line:#23365c;--host-tag:#13203a;
--kube-text:#cdb8ff;--kube-ground:#1a1530;--kube-line:#3a2f63;--kube-tag:#221a3d;--hot-ground:#1d180e;--hot-line:#6b5521;
--mono:ui-monospace,"JetBrains Mono","SFMono-Regular",Menlo,Consolas,monospace}
*{box-sizing:border-box}
html,body{margin:0;background:var(--ground);color:var(--text);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
[hidden]{display:none!important}
h1,h2,h3{margin:0}
h2{font-size:15px;font-weight:600}
p{margin:0}
a{color:var(--cyan-text)}
button,select,input,textarea{font:inherit;color:var(--text)}
button{min-height:40px;padding:0 14px;border-radius:8px;border:1px solid var(--line2);background:none;cursor:pointer}
button:hover{border-color:#55606e}
button:focus-visible,select:focus-visible,input:focus-visible,textarea:focus-visible{outline:2px solid var(--cyan);outline-offset:2px}
button:disabled{opacity:.5;cursor:default}
button.primary{background:var(--cyan);color:var(--ink);border:0;font-weight:600}
button.danger{border-color:#ff9d8f;color:var(--bad);font-weight:600}
select,input,textarea{background:var(--panel);border:1px solid var(--line2);border-radius:8px;padding:8px 10px;min-height:40px}
textarea{width:100%;resize:vertical}
label{color:var(--muted);display:inline-flex;gap:8px;align-items:center}
label.wide{display:flex;flex-direction:column;align-items:stretch;gap:4px;font-size:12px}
.mono{font-family:var(--mono);font-size:12.5px}
.small{font-size:12.5px}
.muted{color:var(--muted)}
.warn{color:var(--warn)}
.okc{color:var(--ok)}
.error{color:var(--bad);min-height:1.4em}
.grow{flex:1 1 20px}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.row.end{justify-content:flex-end}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.chip{padding:6px 10px;border:1px solid var(--line2);border-radius:6px;color:var(--muted)}
.count{background:var(--warn);color:#20170a;border-radius:999px;padding:0 7px;font-size:12px;font-weight:600}

/* brand */
.brand{font-family:var(--mono);font-weight:700;font-size:19px;letter-spacing:3px;color:var(--cyan)}
.trail-mark{display:inline-flex;align-items:center}
.trail-mark i{width:7px;height:7px;border-radius:50%;background:var(--cyan)}
.trail-mark i:nth-of-type(2){background:var(--cyan2)}.trail-mark i:nth-of-type(3){background:var(--blue)}
.trail-mark b{width:14px;height:1px;background:#3a4656}
.trail-mark em{width:0;height:0;border-left:8px solid var(--blue);border-top:5px solid transparent;border-bottom:5px solid transparent}

.top{display:flex;flex-wrap:wrap;gap:14px;align-items:center;padding:10px 22px;border-bottom:1px solid var(--line);background:var(--top)}
nav{display:flex;flex-wrap:wrap;gap:4px}
nav button{border:0;color:var(--muted)}
nav button[aria-current="page"]{background:#16202c;color:var(--text);font-weight:500}
.view{padding:18px 22px;display:flex;flex-direction:column;gap:16px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0}
.facts{display:grid;grid-template-columns:74px minmax(0,1fr);gap:2px 12px;margin:0}
.facts dt{color:var(--muted)}
.facts dd{margin:0;overflow-wrap:anywhere}
.legend{display:flex;flex-wrap:wrap;gap:16px;align-items:center}
.legend span{display:inline-flex;gap:6px;align-items:center}

/* trace: reads like the terminal chat. The panel fills the window; the lines scroll inside it, and the
   prompt and the status line stay in sight. */
#view-trace{height:calc(100vh - var(--bar,61px));height:calc(100dvh - var(--bar,61px));min-height:400px}
.term{flex:1 1 0;min-height:0;display:flex;flex-direction:column;background:var(--deep);border:1px solid var(--line);border-radius:10px;overflow:hidden;font-family:var(--mono);font-size:13px;line-height:1.6}
.term-head{display:flex;flex-wrap:wrap;gap:2px 14px;align-items:center;min-height:40px;padding:4px 8px 4px 16px;border-bottom:1px solid var(--line);background:var(--top);color:var(--muted)}
.term-head label{gap:6px}
.term-head select{min-height:30px;padding:2px 8px;font:inherit;background:var(--deep)}
.term-head .only::before,.term-head>label::before{content:"·";margin-right:14px;color:#55606e}
.cmd{min-height:32px;padding:0 10px;border:0;color:var(--cyan-text);font:inherit}
.cmd:disabled{color:var(--muted);cursor:default}
.term-body{flex:1 1 0;min-height:0;overflow:auto;padding:10px 16px 6px;display:flex;flex-direction:column;gap:2px}
.term-body:empty::before{content:"Ask about a problem. Each thing Tracer looks at becomes a line here, with how long it took.";color:var(--muted)}
.q{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:10px}
.q:first-child{margin-top:0}
.q b,.you{color:var(--cyan);font-weight:700}
.turn{display:flex;flex-direction:column;gap:2px}
.step{display:flex;gap:10px;align-items:center;width:100%;min-height:28px;padding:0 6px 0 16px;border:0;border-radius:4px;background:none;text-align:left;font:inherit;color:#c9d4e0}
.step:hover:not(:disabled){background:#101722}
.step:disabled{cursor:default;opacity:1}
.step[aria-expanded="true"]{background:#101722}
.step .sm{flex:0 0 12px;display:inline-flex;align-items:center;justify-content:center;color:var(--ok)}
.step .say{min-width:0;overflow-wrap:anywhere}
.step .dots{flex:1 1 20px;min-width:20px;border-bottom:1px dotted var(--line2);transform:translateY(-3px)}
.step .took{color:var(--muted);min-width:44px;text-align:right;white-space:nowrap}
.step.run{color:var(--blue-text)}
.step.off .sm,.step.off{color:var(--muted)}
.step.bad .sm,.step.bad .took{color:var(--warn)}
.spin{display:inline-block;width:10px;height:10px;box-sizing:border-box;border:2px solid var(--line2);border-top-color:var(--cyan);border-radius:50%;animation:spin .8s linear infinite}
.out{margin:2px 0 8px 38px;padding:8px 12px;border-left:2px solid var(--line2);background:var(--top);color:#c9d4e0;font:inherit;white-space:pre-wrap;overflow-wrap:anywhere;max-height:420px;overflow:auto}
.think{display:flex;gap:10px;align-items:center;min-height:28px;padding-left:16px;color:var(--blue-text)}
.think .took{color:var(--muted)}
.answer{display:flex;flex-direction:column;gap:8px;overflow-wrap:anywhere;max-width:1000px;padding:8px 0 2px}
.answer:empty{display:none}
.answer p{white-space:pre-wrap}
.answer p.key{background:#13213a;border-radius:6px;padding:6px 10px}
.answer h3{margin:6px 0 0;font-size:12px;text-transform:uppercase;letter-spacing:.6px;color:var(--muted);font-weight:600}
.answer ul{margin:0;padding-left:20px}
.answer code{background:var(--top);border-radius:4px;padding:1px 5px}
.answer pre{background:var(--top);border-radius:6px;padding:10px 12px;overflow-x:auto;white-space:pre}
.notice{color:var(--warn)}
.info{color:var(--ok)}
/* a fix: prepared in the trace, looked at again in the dialog, then a line for each thing seen while it is watched */
.fixcard{margin:8px 0 4px;padding:8px 12px 10px;border:1px solid var(--line2);border-left:3px solid var(--warn);border-radius:6px;background:var(--top);max-width:1000px}
.fixcard.no{border-left-color:var(--line2)}
.fixcard h4{margin:0 0 4px;font:inherit;font-weight:700;color:var(--warn-text)}
.fixcard.no h4{color:var(--muted)}
.kv{display:grid;grid-template-columns:76px minmax(0,1fr);gap:1px 10px;margin:0}
.kv dt{color:var(--muted)}
.kv dd{margin:0;overflow-wrap:anywhere;white-space:pre-wrap}
.kv dd.cmdline{color:var(--cyan-text)}
.diff{margin-top:8px;padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--deep);font:12.5px/1.5 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;max-height:320px;overflow:auto}
.diff .dfile{color:var(--muted)}
.diff .dat{color:var(--cyan-text)}
.diff .din{color:var(--ok);background:#0f241d}
.diff .dout{color:var(--bad);background:#2a1614}
.fixcard .act{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;margin-top:8px;color:var(--muted)}
.fixcard .act button{min-height:32px;font:inherit}
.fixq b{color:var(--warn)}
.wline{padding-left:38px;color:var(--muted);overflow-wrap:anywhere}
.step.end{cursor:default}
.step.end.good,.step.end.good .sm{color:var(--ok)}
.fixdlg{font-family:var(--mono);font-size:13px;line-height:1.6;display:flex;flex-direction:column;gap:12px}
.fixdlg .type{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;padding:10px 12px;border:1px solid var(--line2);border-radius:8px;background:var(--deep)}
.fixdlg .word{color:var(--warn);font-weight:700;font-size:16px;letter-spacing:.5px;user-select:none}
.fixdlg input{flex:1 1 140px;min-width:0;font:inherit}
.fixdlg .small{color:var(--muted);font-size:12.5px}
.fixlist{display:flex;flex-direction:column;gap:10px;font-family:var(--mono);font-size:13px;line-height:1.5;max-height:60vh;overflow:auto}
.fixlist .fx{display:flex;gap:10px;align-items:flex-start;padding-bottom:10px;border-bottom:1px solid var(--line)}
.fixlist .fx:last-child{border-bottom:0;padding-bottom:0}
.fixlist .fx>div{flex:1 1 auto;min-width:0;overflow-wrap:anywhere}
.fixlist .fx button{min-height:32px;font:inherit;flex:0 0 auto}
.fixlist .how{color:var(--muted)}
.fixlist .how.good{color:var(--ok)}
.fixlist .how.poor{color:var(--warn)}
.term-ask{display:flex;gap:8px;align-items:flex-start;padding:4px 8px 8px 16px;border-top:1px solid var(--line)}
.term-ask .you{padding-top:8px}
.term-ask textarea{flex:1 1 auto;min-width:0;min-height:36px;max-height:160px;padding:8px 0;border:0;border-radius:0;background:none;resize:none;font:inherit;caret-color:var(--cyan)}
.term-ask textarea:focus-visible{outline:0}
.term-ask:focus-within{background:#0c1219}
.term-ask button{min-height:36px}
.term-status{display:flex;flex-wrap:wrap;gap:2px 16px;align-items:center;min-height:36px;padding:3px 8px 3px 16px;border-top:1px solid var(--line);background:var(--panel);font-size:12.5px;color:var(--muted)}
.term-status button{min-height:28px;padding:0 12px;border-radius:6px;font:inherit}
#stop{color:var(--warn-text)}
.st-state{display:inline-flex;gap:8px;align-items:center;font-weight:700}
.st-state i{width:8px;height:8px;border-radius:50%;background:currentColor}
.st-state.work{color:var(--cyan)}
.st-state.work i{animation:blink 1.2s steps(1) infinite}
.st-state.ok{color:var(--ok)}
.st-state.bad{color:var(--warn)}
.st-state.on{color:var(--cyan)}
.st-state.fix{color:var(--warn)}
.st-state.fix i{animation:blink 1.2s steps(1) infinite}
.st-bar{display:inline-flex;gap:3px}
.st-bar:empty{display:none}
.st-bar i{width:10px;height:6px;border-radius:1px;background:var(--line2)}
.st-bar i.on{background:var(--cyan2)}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes blink{50%{opacity:0}}
@media (prefers-reduced-motion:reduce){.spin,.st-state.work i,.st-state.fix i{animation:none}}

/* every page is one panel, as Trace is: a head line, the lines, and a status line that says the state now */
.view.full{height:calc(100vh - var(--bar,61px));height:calc(100dvh - var(--bar,61px));min-height:400px}
.term-head .dot::before{content:"\00b7";margin-right:14px;color:#55606e}
.term-head .brand{font-size:17px}
.term-head .sep{color:#55606e}
.term-head .legend{gap:2px 14px}
.term-head>label[for],.ask-line label{color:var(--cyan);font-weight:700}
.term-head input[type="search"],.ask-line input{flex:0 1 220px;min-width:0;min-height:30px;padding:0 4px;border:0;border-bottom:1px solid var(--line2);border-radius:0;background:none;font:inherit;caret-color:var(--cyan)}
.term-head .seg{display:flex;flex-wrap:wrap;gap:2px}
.cmd[aria-pressed="true"]{background:#13303a;color:var(--text);font-weight:700;border-radius:4px}
.cmd.fixcmd{color:var(--warn-text)}
.term-split{flex:1 1 0;min-height:0;display:flex}
.pane-main,.pane-side,.pane-list,.pane-doc{min-width:0;overflow:auto;padding:10px 16px 14px;display:flex;flex-direction:column}
.pane-main{flex:999 1 560px;gap:2px}
.pane-side{flex:1 1 400px;gap:6px;border-left:1px solid var(--line);background:#0c1219}
.pane-side.wide{flex:0 1 640px}
#map-side{flex-basis:320px}
#map-side.wide{flex-basis:640px}
.pane-main,.pane-side,.pane-list,.pane-doc,.term-body{scrollbar-color:var(--line2) transparent;scrollbar-width:thin}
.pane-list{flex:1 1 420px;padding:8px 10px 12px}
.pane-doc{flex:999 1 520px;gap:8px;border-left:1px solid var(--line);background:#0c1219;padding:12px 18px 16px}
.sect{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline;font:inherit;font-weight:400;color:var(--muted);padding:10px 0 4px;border-bottom:1px solid var(--line)}
.sect h3{font:inherit;font-weight:400}
.pane-main>.sect:first-child,.pane-main>div:first-child>.sect,#problems-pane>.sect,.wall .pane-side>.sect:first-child{padding-top:0}
.ask-line{display:flex;gap:8px;align-items:center}
.ask-line input{flex:1 1 auto}

/* map: two lanes, hosts and Kubernetes, each in its own colour, so neither is taken for the other. A cluster is
   one card under its Supervisor and vSphere namespace. What is selected opens in the pane beside them. */
.rows{display:flex;flex-direction:column}
.pane-main.lanes{flex-direction:row;flex-wrap:wrap;align-items:flex-start;align-content:flex-start;gap:0;padding:0}
.lane{flex:1 1 340px;min-width:0;display:flex;flex-direction:column}
.lane.kube{flex:1.4 1 400px;border-left:1px solid var(--line)}
.lane-head{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline;position:sticky;top:0;z-index:1;padding:9px 16px;font:inherit;font-weight:400;
 color:var(--muted);background:var(--host-ground);border-bottom:1px solid var(--host-line)}
.lane-head b{letter-spacing:2px;text-transform:uppercase;color:var(--host-text)}
.lane.kube .lane-head{background:var(--kube-ground);border-bottom-color:var(--kube-line)}
.lane.kube .lane-head b{color:var(--kube-text)}
.kind{align-self:center;padding:0 6px;border-radius:4px;font-size:11px;text-transform:uppercase;background:var(--host-tag);color:var(--host-text)}
.kind.k{background:var(--kube-tag);color:var(--kube-text)}
.mrow{display:flex;flex-direction:column;gap:6px;padding:10px 16px 12px;border-bottom:1px solid var(--line)}
.mrow.hot{background:var(--hot-ground)}
.mrow .head{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline}
.mrow .name{font-weight:700;font-size:14px;overflow-wrap:anywhere}
.mrow .mark,.grp .mark{margin-left:auto;white-space:nowrap}
.mrow .role{color:var(--muted)}
.mrow .line,.grp .line{color:var(--muted);overflow-wrap:anywhere}
.mrow .why,.grp-why{color:var(--warn-text);overflow-wrap:anywhere}
.grp{display:flex;flex-wrap:wrap;gap:2px 10px;align-items:baseline;padding:10px 16px 6px}
.grp.sub{padding:4px 16px 6px 28px}
.grp .name{font-weight:700;overflow-wrap:anywhere}
.grp-why{padding:0 16px 4px 28px}
.grp-note{padding:12px 16px 6px;color:var(--muted)}
.tree{display:flex;flex-direction:column;gap:10px;margin:2px 16px 12px 34px;padding-left:14px;border-left:1px solid var(--line2)}
.tree.top{margin-left:16px;padding-left:0;border-left:0}
.tree .mrow{padding:10px 12px;border:1px solid var(--line);border-radius:6px}
.tree .mrow.hot{border-color:var(--hot-line)}
.mrow .hostname{min-height:0;padding:0;border:0;border-radius:4px;text-align:left;color:inherit;font:inherit;font-weight:700;font-size:14px;text-decoration:underline;text-decoration-color:var(--line2);text-underline-offset:4px}
.mrow .hostname:hover,.mrow .hostname[aria-pressed="true"]{color:var(--cyan-text);text-decoration-color:var(--cyan)}
.spaces{display:flex;flex-wrap:wrap;gap:6px}
.spaces button{min-height:28px;padding:0 10px;border-radius:4px;font:inherit}
.spaces button.hot{color:var(--warn-text);border-color:#8a6526;background:var(--warn-ground)}
.spaces button[aria-pressed="true"]{outline:2px solid var(--cyan);outline-offset:1px}
.spaces .sys{padding:0 6px;border:0;color:var(--muted);text-decoration:underline;text-align:left}
.squares{display:flex;flex-wrap:wrap;gap:4px}
.squares button,.sq{display:inline-block;width:20px;height:20px;min-height:0;padding:0;border-radius:4px;border:2px solid transparent}
.sq{width:12px;height:12px;border-radius:3px}
.running{background:var(--run)}
.restarting,.unhealthy{background:#3a2a10;border:2px solid var(--warn)!important}
.exited,.created,.dead,.paused,.removing{background:none;border:2px dashed #7b8794!important}
.squares button[aria-pressed="true"]{outline:2px solid var(--cyan);outline-offset:2px}
.listlink{align-self:flex-start;min-height:24px;padding:0;border:0;color:var(--muted);font:inherit;text-align:left;text-decoration:underline;text-decoration-color:var(--line2);text-underline-offset:3px}
.listlink:hover,.listlink[aria-pressed="true"]{color:var(--cyan-text);text-decoration-color:var(--cyan)}
.meters{display:flex;flex-wrap:wrap;gap:2px 14px;align-items:center;color:var(--muted)}
.lane .mt{gap:6px}.lane .meter{width:44px}
.mt{display:inline-flex;gap:8px;align-items:center;white-space:nowrap}
.meter{display:inline-block;width:60px;height:6px;border-radius:3px;background:var(--line)}
.meter span{display:block;height:6px;border-radius:3px;background:var(--cyan2)}
.meter span.high{background:var(--warn)}
.probs{display:flex;flex-direction:column}
.prob{display:flex;flex-direction:column;gap:1px;padding:8px 0 4px;border-bottom:1px solid var(--line)}
.prob .pline{display:flex;gap:10px;overflow-wrap:anywhere}
.prob .pm{flex:none;color:var(--muted)}
.prob.hot .pm{color:var(--warn)}
.prob .psub{padding-left:22px;overflow-wrap:anywhere}
.prob .pacts{display:flex;flex-wrap:wrap;gap:0 4px;padding-left:12px}
#container-pane,#host-pane,#space-pane,#pod-pane{display:flex;flex-direction:column;gap:8px}
.pane-head{display:flex;flex-wrap:wrap;gap:2px 12px;align-items:baseline;color:var(--muted);padding-bottom:4px;border-bottom:1px solid var(--line)}
.pane-head h2{font:inherit;font-weight:700;font-size:14px;color:var(--text);overflow-wrap:anywhere}
.pane-acts{display:flex;flex-wrap:wrap;gap:4px 12px;align-items:center}
.hplist{display:flex;flex-direction:column;gap:1px}
.wl{display:flex;flex-direction:column;gap:1px;padding:8px 0;border-top:1px solid var(--line)}
.wl:first-child{border-top:0}
.wlhead{display:flex;justify-content:space-between;gap:8px;padding-bottom:2px}
.pod{display:grid;grid-template-columns:14px minmax(0,1fr);gap:8px;align-items:center;text-align:left;width:100%;
 min-height:36px;padding:3px 6px;border:0;border-radius:4px;background:none;font:inherit}
.pod:hover{background:#101722}
.pod .n{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pod .small{font-size:12px}
.pod.hot{background:var(--warn-ground)}
.pod.old{opacity:.65}
.logtools{align-items:center}
.logtools .cmd{min-height:28px}
.logs{background:var(--deep);border:1px solid var(--line);border-radius:6px;padding:8px 10px;max-height:420px;overflow-y:auto;overflow-x:hidden;font-size:12px;line-height:1.45}
.logs.nowrap{overflow-x:auto}
.ll{display:grid;grid-template-columns:62px minmax(0,1fr);gap:0 8px;padding:1px 0}
.ll .t{color:var(--muted)}
.ll .m{white-space:pre-wrap;overflow-wrap:anywhere}
.logs.nowrap .ll .m{white-space:pre;overflow-wrap:normal}
.ll.err .m{color:var(--bad)}
.ll.wrn .m{color:var(--warn-text)}
.ll.more .m{padding-left:12px}

/* what changed: one lane per host and cluster, then the same entries as lines */
.changes-body{padding:0;gap:0}
.river-box{flex:none;display:flex;flex-direction:column;gap:6px;padding:10px 16px 8px;border-bottom:1px solid var(--line)}
.river-box .legend{gap:2px 14px;font-size:12px;color:var(--muted)}
.river{overflow-x:auto;padding-right:12px}
.river-grid{min-width:680px;display:grid;grid-template-columns:110px minmax(0,1fr);align-items:center}
.river-grid .times{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;padding-top:2px}
.lane-name{color:var(--muted);padding-right:8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.track{position:relative;height:34px;border-bottom:1px dotted var(--line2)}
.gap,.track .off{background:repeating-linear-gradient(135deg,#2a3442 0 4px,transparent 4px 8px)}
.legend .gap{display:inline-block;width:18px;height:12px;border-radius:3px}
.track .off{position:absolute;top:8px;height:18px;border-radius:3px}
.mk{position:absolute;top:5px;min-height:0;padding:0 2px;border:0;border-radius:3px;background:none;transform:translateX(-50%);font:15px/24px var(--mono);cursor:pointer}
.mk::before{content:"\25c6";color:var(--cyan)}
.mk.cluster::before{color:var(--blue-text)}
.mk.problem::before{content:"\25b2";color:var(--warn)}
.mk.cleared::before{content:"\25cf";color:var(--ok)}
.mk.traced::before{content:"\25c7";color:#c3b2f7}
.legend .mk{position:static;transform:none;display:inline-block;padding:0;font:13px/1 var(--mono);cursor:default}
.mk[aria-pressed="true"]{outline:2px solid var(--cyan);outline-offset:1px}
.joint{position:absolute;top:16px;height:0;border-top:2px solid var(--ok);pointer-events:none}
.joint.maybe{border-top:2px dashed var(--warn)}
.joint-key{display:inline-block;width:18px;border-top:2px solid var(--ok)}
.linkline{color:var(--ok)}
.linkline.maybe{color:var(--warn-text)}
.traceline{color:#c3b2f7}
.auto-note{display:flex;flex-wrap:wrap;gap:10px;align-items:center;border-color:#7c5cd6;background:#17142a}
.lines{display:flex;flex-direction:column}
#changes{padding:6px 10px 10px}
#changes>p{padding:4px 6px}
.cl{display:grid;grid-template-columns:28px 46px 110px 16px minmax(0,1fr);grid-template-areas:"pk tm ln gl tx";gap:0 10px;align-items:baseline;
 width:100%;min-height:28px;padding:1px 6px;border:0;border-radius:4px;background:none;text-align:left;font:inherit}
.dated .cl{grid-template-columns:28px 100px 110px 16px minmax(0,1fr)}
.cl:hover{background:#101722}
.cl[aria-pressed="true"]{background:#13303a}
.cl .pk{grid-area:pk;color:var(--muted)}
.cl[aria-pressed="true"] .pk{color:var(--cyan)}
.cl .tm{grid-area:tm;color:var(--muted);white-space:nowrap}
.cl .ln{grid-area:ln;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cl .gl{grid-area:gl;color:var(--cyan)}
.cl.cluster .gl{color:var(--blue-text)}
.cl.problem .gl{color:var(--warn)}
.cl.cleared .gl{color:var(--ok)}
.cl.traced .gl{color:#c3b2f7}
.cl .tx{grid-area:tx;min-width:0;overflow-wrap:anywhere}
.cl.problem .tx{color:var(--warn-text)}
.cl .linkline{display:block}
#picked-bar{display:inline-flex;gap:8px}

/* library: the list beside what is open */
.li{display:flex;flex-direction:column;width:100%;min-height:0;padding:6px 8px;border:0;border-left:2px solid transparent;border-radius:0 4px 4px 0;background:none;text-align:left;font:inherit}
.li:hover{background:#101722}
.li[aria-pressed="true"]{border-left-color:var(--cyan);background:#13213a}
.li .sub{color:var(--muted)}
.li span{overflow-wrap:anywhere}
#library-list>p{padding:6px 8px}
.pane-doc h2{font:inherit;font-weight:700;font-size:15px;overflow-wrap:anywhere}
.doc{display:flex;flex-direction:column;gap:2px;max-width:860px;overflow-wrap:anywhere}
.doc .dh{margin-top:8px;font-size:12px;letter-spacing:.6px;color:var(--muted);font-weight:600}
.doc .dh:first-child{margin-top:0}
.doc .dt{white-space:pre-wrap}

/* sign in */
.login{max-width:440px;margin:12vh auto 0;font-size:14px}
.login-body{display:flex;flex-direction:column;gap:12px;padding:18px 18px 6px}
.login .ask-line label{flex:0 0 96px}
.login .ask-line input{min-height:44px}
.login .term-head{min-height:44px;padding:6px 18px}
.login .term-status{min-height:52px;padding:4px 8px 4px 18px}
.login .term-status button{min-height:40px;padding:0 18px;font-size:14px}

/* top bar: icon tabs, glowing underline, status pill */
.top{min-height:60px;padding-top:0;padding-bottom:0;background:linear-gradient(180deg,#0f1620,#0b1017)}
nav{align-self:stretch}
nav button{display:inline-flex;align-items:center;gap:8px;position:relative;border-radius:0;min-height:60px;padding:0 14px;font-weight:500}
nav button:hover{color:var(--text)}
nav button[aria-current="page"]{background:none;color:var(--text)}
nav button[aria-current="page"]::after{content:"";position:absolute;left:10px;right:10px;bottom:-1px;height:3px;border-radius:3px 3px 0 0;
 background:linear-gradient(90deg,var(--cyan),var(--blue));box-shadow:0 0 12px rgba(51,225,255,.7)}
nav button[aria-current="page"] .ic{color:var(--cyan)}
.ic{width:18px;height:18px;flex:none;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.live{display:inline-flex;align-items:center;gap:5px;border:1px solid #1d5d6b;border-radius:999px;padding:0 7px;font-size:11.5px;font-weight:600;color:var(--cyan)}
.live i{width:6px;height:6px;border-radius:50%;background:var(--cyan);box-shadow:0 0 6px var(--cyan)}
.pill{display:inline-flex;align-items:center;gap:8px;min-height:34px;border-radius:999px;padding:0 12px;font-size:13px}
.pill.bad{color:var(--warn-text);border-color:#8a6526;background:var(--warn-ground)}
.pill.good{color:var(--ok);border-color:#1f5a47;background:#0f241d}
.pill b{font-size:15px}
.checked-note.late{color:var(--warn)}
.wallbtn{display:inline-flex;align-items:center;gap:6px;min-height:34px;padding:0 12px;font-size:13px;color:var(--cyan-text)}
body[data-view="map"] #status-pill,body[data-view="map"] #top-checked{display:none}
.lbl.short{display:none}
/* wall screen: the same panel, in type a room can read */
body.walling .top{position:fixed;inset:0 0 auto;z-index:8;transform:translateY(-100%);transition:transform .2s}
body.walling.peek .top{transform:none}
.wall{height:100vh;height:100dvh;min-height:480px;padding:18px 22px;display:flex;flex-direction:column}
.wall .term{font-size:18px;line-height:1.5}
.wall .term-head{min-height:48px;padding:6px 24px;gap:6px 18px;font-size:16px}
.wall .term-head .brand{font-size:20px}
.wallstate{display:flex;flex-wrap:wrap;gap:8px 32px;align-items:baseline;padding:20px 24px 16px;border-bottom:1px solid var(--line)}
.state{display:flex;gap:18px;align-items:baseline;font-weight:700;font-size:54px;line-height:1.1;color:var(--muted)}
.state.bad{color:var(--warn)}
.state.good{color:var(--ok)}
.ring{font-size:.72em}
.ring::before{content:"\25cf"}
.state.bad .ring::before{content:"\25b2"}
.clock{font-weight:700;font-size:54px;line-height:1.1;font-variant-numeric:tabular-nums}
#wall-checked.late{color:var(--warn)}
.wall .pane-main{flex:999 1 620px;padding:14px 24px 18px;gap:14px}
.wall .pane-side{flex:1 1 460px;padding:14px 24px 18px;gap:2px}
.wall .sect{font-size:15px}
.wrows{display:flex;flex-direction:column}
.wrow{display:flex;flex-wrap:wrap;gap:2px 20px;align-items:baseline;padding:9px 0;border-bottom:1px solid var(--line)}
.wrow .nm{flex:0 0 190px;font-weight:700;font-size:22px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.wrow .st{flex:0 0 170px;font-weight:700}
.wrow .ln{flex:1 1 240px;min-width:0;color:var(--muted);font-size:16px;overflow-wrap:anywhere}
.wsq{flex:1 0 100%;display:flex;flex-wrap:wrap;gap:3px;padding-top:2px}
.wsq i{width:12px;height:12px;border-radius:3px;background:var(--run)}
.wsq i.u{background:#3a2a10;outline:2px solid var(--warn);outline-offset:-2px}
.wsq i.x{background:none;outline:2px dashed #7b8794;outline-offset:-2px}
#wall-k8s-more{font-size:15px;padding-top:6px}
.need{display:flex;flex-direction:column;margin-bottom:10px}
.nitem{display:flex;flex-direction:column;gap:2px;padding:9px 0 11px;border-bottom:1px solid var(--line)}
.nitem .t1{font-size:20px;font-weight:700;overflow-wrap:anywhere}
.nitem .t1::before{content:"\25b2";color:var(--warn);margin-right:12px}
.nitem.fine .t1::before{content:"\25cf";color:var(--ok)}
.nitem .t2,.nitem .t3{padding-left:32px;font-size:16px;overflow-wrap:anywhere}
.nitem .t2{color:var(--muted)}
.nitem .t3{color:var(--warn-text)}
.recent{display:flex;flex-direction:column;font-size:16px}
.recent div{display:flex;gap:14px;min-height:28px;overflow-wrap:anywhere}
.recent .tm{flex:none;color:var(--muted)}
.wall .term-status{min-height:40px;padding:4px 24px;font-size:15px}
@media (prefers-reduced-motion:reduce){body.walling .top{transition:none}}

.veil{position:fixed;inset:0;background:rgba(5,8,12,.72);display:flex;align-items:center;justify-content:center;padding:16px;z-index:10}
.dialog{width:min(720px,100%);max-height:90vh;overflow:auto;display:flex;flex-direction:column;gap:12px}
@media (max-width:900px){.term-split{flex-direction:column;overflow:auto}
 .pane-main,.pane-side,.pane-list,.pane-doc,.pane-side.wide,.wall .pane-main,.wall .pane-side{flex:none;overflow:visible;border-left:0}
 .pane-side,.pane-doc{border-top:1px solid var(--line)}}
@media (max-width:720px){.step .dots{display:none}.step .took{margin-left:auto}.term-head .only,#st-hint,.term-status .hint{display:none}
 .term-head .sep,.term-head .dot::before,.term-head>label::before{display:none}
 .view{padding:14px 16px}.squares button{width:26px;height:26px}
 .cl{grid-template-columns:24px 44px 14px minmax(0,1fr);grid-template-areas:"pk tm gl tx" ". . . ln"}
 .dated .cl{grid-template-columns:24px 92px 14px minmax(0,1fr)}
 .wall{padding:10px}.wallstate{padding:14px 16px 12px}.state,.clock{font-size:30px}.wall .term{font-size:15px}
 .wrow .nm{flex-basis:140px;font-size:18px}.wrow .st{flex-basis:120px}.nitem .t1{font-size:17px}
 .top{gap:10px;padding:0 16px;min-height:56px}
 #who,#top-checked,#top-login,#wall-open{display:none}
 .lbl.long{display:none}.lbl.short{display:inline}
 .pill .pw{display:none} #sign-out{min-height:34px;padding:0 10px;font-size:13px}
 nav{position:fixed;left:0;right:0;bottom:0;z-index:7;background:#0e141c;border-top:1px solid var(--line);justify-content:space-around;
  padding:0 4px env(safe-area-inset-bottom,0px);align-self:auto}
 nav button{flex:1;flex-direction:column;gap:2px;min-height:60px;padding:6px 2px 0;font-size:11px;justify-content:center}
 nav button .count,nav button .live{position:absolute;top:4px;left:50%;margin-left:6px;font-size:10px;padding:0 5px}
 nav button[aria-current="page"]::after{top:0;bottom:auto;border-radius:0 0 3px 3px}
 #app{padding-bottom:70px}
}
'''

JS = r'''"use strict";
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var each = function (sel, fn) { Array.prototype.forEach.call(document.querySelectorAll(sel), fn); };
  var me = null, chat = null, next = 0, busy = false, polling = false;
  var turn = null, raw = "", drawTimer = 0, health = null, timer = 0, view = "trace";
  var trace = null, hours = 6, kind = "cases", library = null, openDoc = null, picked = {}, changes = null, chosen = null;
  var space = null, spaceAt = 0, podOpen = null, showSystem = {};   // the namespace and pod open on the Map
  var riverFresh = true;   // the lanes were just loaded: show their newest end
  var hostOpen = null, hostDrawn = "";   // the host whose containers are listed on the Map, and what the list showed last

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); }
  // On a narrow window the two panes of a page sit one under the other: what was just opened is brought into view.
  function stacked() { return !!window.matchMedia && window.matchMedia("(max-width: 900px)").matches; }
  // the same words as links.say on the server
  function linkText(l) {
    var when = l.gap < 60 ? "at about the same time as" : Math.round(l.gap / 60) + " min after";
    return (l.strength === "maybe" ? "maybe: " : "") + when + ": " + l.text;
  }
  function short(text, n) { text = String(text || "").replace(/\s+/g, " ").trim(); return text.length > n ? text.slice(0, n - 1) + "…" : text; }

  function api(method, path, body) {
    var opt = { method: method, credentials: "same-origin", headers: { "X-Requested-With": "troubleshooter" } };
    if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    return fetch(path, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (r.status === 401 && path !== "/api/login") { showLogin(); throw new Error("Sign in first."); }
        if (!r.ok) throw new Error(data.error || "The request failed (" + r.status + ").");
        return data;
      });
    });
  }

  // ---------- in-page dialog: every confirm and notice goes through here ----------
  // o.body: an element shown under the text. o.setup(d): called once it is open, with d.buttons (in order) and
  // d.close(value), for a dialog that has its own fields.
  function dialog(o) {
    return new Promise(function (resolve) {
      var back = document.activeElement;
      $("dialog-title").textContent = o.title;
      $("dialog-text").textContent = o.text || "";
      $("dialog-text").hidden = !o.text;
      var body = $("dialog-body");
      clear(body);
      body.hidden = !o.body;
      if (o.body) body.appendChild(o.body);
      var input = $("dialog-input");
      input.hidden = o.input === undefined;
      input.value = o.input || "";
      var row = $("dialog-buttons"), made = [];
      clear(row);
      function close(value) {
        $("dialog").hidden = true;
        document.removeEventListener("keydown", onKey);
        clear(body);
        if (back && back.focus) back.focus();
        resolve(value);
      }
      (o.buttons || [{ label: "Close", value: true }]).forEach(function (b) {
        var btn = el("button", b.cls || "", b.label);
        btn.type = "button";
        btn.disabled = !!b.disabled;
        btn.addEventListener("click", function () { close(b.value === "input" ? input.value : b.value); });
        row.appendChild(btn);
        made.push(btn);
      });
      function onKey(e) { if (e.key === "Escape") { row.lastChild.click(); } }
      document.addEventListener("keydown", onKey);
      $("dialog").hidden = false;
      if (o.setup) o.setup({ buttons: made, close: close });
      else (o.input === undefined ? row.firstChild : input).focus();
    });
  }
  function tell(title, text) { return dialog({ title: title, text: text }); }
  function failed(e) { tell("That did not work", e.message); }

  // ---------- time ----------
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function clock(seconds) {
    var d = new Date(seconds * 1000), now = new Date();
    var t = two(d.getHours()) + ":" + two(d.getMinutes());
    if (d.toDateString() === now.toDateString()) return t;
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + " " + t;
  }
  function until(time) {   // how long from now until an epoch time
    var s = Math.max(0, Math.floor(time - Date.now() / 1000));
    return s < 5400 ? Math.max(1, Math.round(s / 60)) + " min" : Math.round(s / 3600) + " h";
  }
  var SOON = 2 * 3600;      // a login that ends within this is said on its card and in the top bar
  function endsSoon(c) { return !c.expired && c.expires > 0 && c.expires - Date.now() / 1000 < SOON; }
  function ago(seconds) {
    var s = Math.max(0, Math.floor(Date.now() / 1000 - seconds));
    if (s < 90) return s + " s";
    if (s < 5400) return Math.round(s / 60) + " min";
    if (s < 129600) return Math.round(s / 3600) + " h";
    return Math.round(s / 86400) + " days";
  }

  // ---------- signing in ----------
  function showLogin() {
    $("app").hidden = true;
    $("login").hidden = false;
    $("login-user").focus();
  }
  $("login-form").addEventListener("submit", function (e) {
    e.preventDefault();
    $("login-error").textContent = "";
    api("POST", "/api/login", { user: $("login-user").value, password: $("login-password").value })
      .then(function () { $("login-password").value = ""; start(); })
      .catch(function (err) { $("login-error").textContent = err.message; });
  });
  $("sign-out").addEventListener("click", function () {
    api("POST", "/api/logout", {}).then(function () { sessionStorage.removeItem("chat"); location.reload(); }).catch(failed);
  });

  function start() {
    api("GET", "/api/me").then(function (data) {
      me = data;
      $("login").hidden = true;
      $("app").hidden = false;
      $("who").textContent = me.user + " · " + me.host + (me.model ? " · " + me.model : "");  // the model only with web-show-model "on"
      $("only-note").textContent = me.approver ? "a fix runs only on your word" : "this page looks only";
      fill($("host"), [""].concat(me.hosts), function (h) { return h || "any"; });
      $("host-pick").hidden = me.hosts.length < 2;
      fill($("context"), me.contexts, function (c) { return c; });
      $("context-pick").hidden = !me.kubernetes;
      show(location.hash.slice(1) || "map");
      openChat();
      refresh();
      clearInterval(timer);
      timer = setInterval(refresh, 10000);
    }).catch(function () { showLogin(); });
  }
  function fill(select, values, label) {
    clear(select);
    values.forEach(function (v) { var o = el("option", "", label(v)); o.value = v; select.appendChild(o); });
  }

  // ---------- views ----------
  var views = ["map", "trace", "changes", "wall", "library"];
  var old = { chat: "trace", health: "map", console: "wall" };
  function show(name) {
    name = old[name] || name;
    if (views.indexOf(name) < 0) name = "map";
    view = name;
    views.forEach(function (v) { $("view-" + v).hidden = v !== name; });
    document.body.dataset.view = name;   // the top bar leaves the state to the Map's own status line while the Map is open
    document.body.classList.toggle("walling", name === "wall");
    document.body.classList.remove("peek");
    if (name !== "wall" && document.fullscreenElement) document.exitFullscreen().catch(function () {});
    each("nav button", function (b) {
      if (b.dataset.view === name) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
    if (location.hash.slice(1) !== name) history.replaceState(null, "", "#" + name);
    fitBar();   // every page is a panel that fills the window under the top bar
    if (name === "map" && health) drawMap();
    if (name === "trace" && follow) toBottom();   // lines that came while it was hidden
    if (name === "changes") loadChanges();
    if (name === "wall") drawWall();
    if (name === "library") loadLibrary();
  }
  window.addEventListener("hashchange", function () { var want = location.hash.slice(1); if (me && want && want !== view) show(want); });
  each("nav button", function (b) { b.addEventListener("click", function () { show(b.dataset.view); }); });

  // Every 10 s: what the watch last saw, for the map and the badge. The watch itself looks every watch-seconds.
  function refresh() {
    if (!me) return;
    api("GET", "/api/health").then(function (h) {
      health = h;
      if (h.contexts && h.contexts.join("\n") !== (me.contexts || []).join("\n")) {   // a login came or went since the page loaded
        var was = $("context").value;
        me.contexts = h.contexts; me.kubernetes = h.contexts.length > 0;
        fill($("context"), me.contexts, function (c) { return c; });
        if (me.contexts.indexOf(was) >= 0) $("context").value = was;
        $("context-pick").hidden = !me.kubernetes;
      }
      var n = h.problems.length;
      $("map-count").hidden = !n; $("map-count").textContent = n;
      drawTop();
      if (view === "map") drawMap();
      if (view === "map" && space && !$("space-pane").hidden && Date.now() - spaceAt > 55000) loadSpace();
      if (view === "wall") drawWall();
    }).catch(function () { drawTop(true); });
  }

  // ================= Trace =================
  // A trace reads like the terminal chat: the question, a line for each step with how long it took, then the
  // answer. The status line under it always says what is happening now, so a slow model never looks dead.
  var skew = 0, ticker = 0;   // skew: the hub's clock minus this browser's, so running times are right on any PC
  // The top bar wraps to two rows on a narrow window, or when a badge appears: the trace panel is told its
  // real height, so the status line never slips below the window.
  function fitBar() {
    var top = document.querySelector("header.top"), nav = top.querySelector("nav");
    var below = getComputedStyle(nav).position === "fixed" ? nav.offsetHeight : 0;   // on a phone the menu sits at the bottom
    document.documentElement.style.setProperty("--bar", (top.offsetHeight + below + 1) + "px");
  }
  if (window.ResizeObserver) new ResizeObserver(fitBar).observe(document.querySelector("header.top"));
  window.addEventListener("resize", fitBar);
  function serverNow() { return Date.now() / 1000 + skew; }
  function secs(n) { return n < 1 ? "<1 s" : n < 60 ? Math.round(n) + " s" : mmss(n); }
  function mmss(n) { n = Math.max(0, Math.floor(n)); return Math.floor(n / 60) + ":" + ("0" + n % 60).slice(-2); }
  function atBottom() { var t = $("talk"); return t.scrollHeight - t.scrollTop - t.clientHeight < 40; }
  function toBottom() { var t = $("talk"); t.scrollTop = t.scrollHeight; lastTop = t.scrollTop; }
  // The newest line stays in view until the reader scrolls up to read, and again once they scroll back down.
  // Only a move upward counts as reading: the box also changes size by itself (the Stop button appears, the
  // prompt grows), and that must not be taken for the reader leaving the bottom.
  var follow = true, lastTop = 0, fixCards = {};   // fixCards: each prepared fix on screen, by its number
  $("talk").addEventListener("scroll", function () {
    var top = $("talk").scrollTop;
    if (atBottom()) follow = true;
    else if (top < lastTop - 4) follow = false;
    lastTop = top;
  });
  if (window.ResizeObserver) new ResizeObserver(function () { if (follow) toBottom(); }).observe($("talk"));
  function freshTrace() {
    // asked, ended: when the question now on screen was put and when its answer was done; last: the newest event
    // fix: "" or, while an approved fix is carried out, "running" then "watching" (for `watch` seconds from watchAt)
    trace = { title: "", started: 0, by: "", turn: 0, of: 0, limit: 0, asked: 0, ended: 0, last: 0, writing: false,
              fix: "", watch: 0, watchAt: 0 };
    fixCards = {};
    drawStatus();
  }
  function openChat(id) {
    var saved = id || sessionStorage.getItem("chat");
    var got = saved ? Promise.resolve({ id: saved }) : api("POST", "/api/chat", {});
    got.then(function (c) {
      chat = c.id; next = 0;
      sessionStorage.setItem("chat", chat);
      $("trace-auto").hidden = true;
      clear($("talk"));
      turn = null;
      follow = true;
      freshTrace();
      poll();
    }).catch(failed);
  }
  function poll() {
    if (polling || !chat) return;
    polling = true;
    api("GET", "/api/chat/" + chat + "/events?after=" + next).then(function (data) {
      polling = false;
      if (data.now) skew = data.now - Date.now() / 1000;
      data.events.forEach(handle);
      next = data.next;
      setBusy(data.busy);
      if (data.context && $("context").value !== data.context) $("context").value = data.context;
      $("trace-auto").hidden = !data.auto;
      if (!data.auto) sessionStorage.setItem("mine", chat);
      if (data.busy) poll();
    }).catch(function (err) {
      polling = false;
      if (/gone/.test(err.message)) {
        sessionStorage.removeItem("chat");
        if (sessionStorage.getItem("mine") === chat) sessionStorage.removeItem("mine");
        openChat(sessionStorage.getItem("mine") || undefined);
      }
      else if (busy) setTimeout(poll, 3000);
    });
  }
  function setBusy(b) {
    busy = b;
    drawTop();
    $("ask").disabled = b; $("report").disabled = b; $("case").disabled = b; $("new").disabled = b;
    $("context").disabled = b;
    each("#talk .fixcard .act button", function (x) { x.disabled = b; });   // one thing at a time in a trace
    $("stop").hidden = !b;
    if (b && !ticker) ticker = setInterval(drawStatus, 1000);   // the running times move every second
    if (!b && ticker) { clearInterval(ticker); ticker = 0; }
    drawStatus();
  }
  function newTurn() {
    if (turn) turn.think.hidden = true;   // the turn before is over: its "Thinking" line must not stay behind
    var box = el("div", "turn");
    var steps = el("div", "slines");
    var think = el("div", "think");
    think.hidden = true;
    think.appendChild(el("span", "spin")); think.appendChild(el("span", "what", "")); think.appendChild(el("span", "took", ""));
    var answer = el("div", "answer");
    box.appendChild(steps); box.appendChild(think); box.appendChild(answer);
    $("talk").appendChild(box);
    turn = { box: box, steps: steps, think: think, answer: answer, rows: {}, over: false };   // over: its work has ended
    raw = "";
  }
  function handle(e) {
    if (e.at) trace.last = e.at;
    if (e.t === "ask") {
      if (!trace.title) {
        var auto = /^Auto-trace\. The watch found a new problem at [0-9:]+ on [^:]+: ([^\n]+)/.exec(e.d);
        trace.title = auto ? "Auto-trace: " + auto[1] : e.d;
        trace.by = auto ? "Tracer" : me ? me.user : "";
        trace.started = e.time || e.at || Math.floor(Date.now() / 1000);
      }
      var q = el("div", "q");
      q.appendChild(el("b", "", "you> "));
      q.appendChild(document.createTextNode(e.d));
      $("talk").appendChild(q);
      newTurn();
      trace.asked = e.at || 0; trace.ended = 0; trace.turn = 0; trace.writing = false;
    } else if (e.t === "new") {
      clear($("talk")); turn = null; freshTrace();
    } else if (e.t === "fixrun") {   // an approver typed the word: what follows is the fix, and then what it means
      var fq = el("div", "q fixq");
      fq.appendChild(el("b", "", e.back ? "undo> " : "fix> "));
      fq.appendChild(document.createTextNode(e.d + "  \u00b7 approved by " + e.by));
      $("talk").appendChild(fq);
      newTurn();
      if (!trace.title) { trace.title = e.d; trace.by = e.by; trace.started = e.at || Math.floor(Date.now() / 1000); }
      trace.asked = e.at || 0; trace.ended = 0; trace.turn = 0; trace.limit = 0; trace.writing = false;
      trace.fix = "running"; trace.watch = e.limit || 0; trace.watchAt = 0;
      var done = fixCards[e.n];
      if (done) {
        clear(done.act);
        done.act.appendChild(el("span", "", "Approved by " + e.by + " at " + clock(e.at || Date.now() / 1000) + ". How it went is below."));
        done.card.classList.add("no");
      }
    } else {
      if (!turn) newTurn();
      if (e.t === "turn") {
        trace.turn = e.n; trace.of = e.of; trace.limit = e.limit;
      } else if (e.t === "step") {
        var row = { at: e.at || 0, done: false, loaded: false };
        row.b = el("button", "step run");
        row.b.type = "button";
        row.b.disabled = true;
        row.b.setAttribute("aria-expanded", "false");
        row.mk = el("span", "sm");
        row.mk.appendChild(el("span", "spin"));
        row.took = el("span", "took", "");
        row.b.appendChild(row.mk); row.b.appendChild(el("span", "say", e.d)); row.b.appendChild(el("span", "dots")); row.b.appendChild(row.took);
        row.out = el("pre", "out");
        row.out.hidden = true;
        row.b.addEventListener("click", function () { toggleEvidence(row, e.n); });
        var line = el("div", "srow");
        line.appendChild(row.b); line.appendChild(row.out);
        turn.steps.appendChild(line);
        turn.rows[e.n] = row;
        trace.writing = false;
      } else if (e.t === "result") {
        var r = turn.rows[e.n];
        if (r) {
          r.done = true;
          r.b.className = e.ok === false ? "step bad" : "step"; r.b.disabled = false;
          clear(r.mk); r.mk.textContent = e.ok === false ? "!" : "\u2713";   // refused or failed: its output says why
          r.took.textContent = r.at && e.at ? secs(e.at - r.at) : "";
        }
      } else if (e.t === "text") {
        raw += e.d;
        trace.writing = true;
        if (!drawTimer) drawTimer = setTimeout(draw, 120);
      } else if (e.t === "fix") {      // the model prepared a fix: looked at, shown, nothing changed
        var card = el("div", "fixcard"), act = el("div", "act");
        card.appendChild(el("h4", "", "== Fix prepared =="));
        card.appendChild(kv(fixRows(e)));
        if (e.diff && e.diff.length) card.appendChild(diffBox(e.diff));
        if (me && me.approver) {
          var go = el("button", "primary", "Review and run");
          go.type = "button";
          go.disabled = busy;
          go.addEventListener("click", function () { reviewFix({ n: e.n }); });
          act.appendChild(go);
          act.appendChild(el("span", "", "Nothing has been changed. It runs only when you type the word shown."));
        } else {
          act.appendChild(el("span", "", "Nothing has been changed. An account named in web-approvers can run it from this page."));
        }
        card.appendChild(act);
        turn.box.appendChild(card);
        fixCards[e.n] = { card: card, act: act };
      } else if (e.t === "refused") {  // a check before the fix failed: it is not offered, and this says why
        var no = el("div", "fixcard no");
        no.appendChild(el("h4", "", "== Fix not offered =="));
        no.appendChild(kv([["Action", e.d], ["Refused", e.why], ["Instead", e.instead]]));
        turn.box.appendChild(no);
      } else if (e.t === "watch") {    // a line while an approved fix runs and is watched
        turn.steps.appendChild(el("div", "wline", e.d));
        if (/^Done\./.test(e.d) && /Watching/.test(e.d)) { trace.fix = "watching"; trace.watchAt = e.at || 0; }
      } else if (e.t === "fixend") {
        var good = e.outcome === "fixed", poor = ["did not help", "new problem", "failed to run"].indexOf(e.outcome) >= 0;
        var end = el("div", "step end" + (good ? " good" : poor ? " bad" : " off"));
        end.appendChild(el("span", "sm", good ? "\u2713" : poor ? "!" : "\u00b7"));
        end.appendChild(el("span", "say", e.label + ": " + e.d));
        turn.steps.appendChild(end);
        trace.fix = "";
      } else if (e.t === "notice") {
        turn.box.appendChild(el("p", "notice", e.d));
      } else if (e.t === "saved") {
        turn.box.appendChild(el("p", "info", e.d));
      } else if (e.t === "case") {
        offerCase(e.d);
      } else if (e.t === "done") {
        draw();
        trace.ended = e.at || trace.last; trace.writing = false; trace.fix = "";
        turn.over = true;
        turn.think.hidden = true;
        Object.keys(turn.rows).forEach(function (k) {
          var r = turn.rows[k];   // a step that never came back: the answer was stopped
          if (!r.done) { r.done = true; r.b.className = "step off"; clear(r.mk); r.mk.textContent = "\u00b7"; r.took.textContent = "stopped"; }
        });
      }
    }
    drawStatus();
    if (follow) toBottom();
  }
  function draw() {
    clearTimeout(drawTimer); drawTimer = 0;
    if (!turn) return;
    var keep = follow;   // redrawing the answer moves the scroll position: decide before it does
    clear(turn.answer);
    render(raw, turn.answer);
    if (keep) { toBottom(); follow = true; }
  }
  // The status line, the "thinking" line and the time on a running step: drawn again every second while busy.
  function drawStatus() {
    if (!trace) return;
    var asked = !!trace.title;
    $("trace-sub").textContent = asked
      ? (trace.by === "Tracer" ? "auto-trace" : "trace") + " started " + clock(trace.started) + (trace.by && trace.by !== "Tracer" ? " by " + trace.by : "")
      : "new trace";
    var state = $("st-state"), fixing = busy && trace.fix;
    state.className = "st-state" + (fixing ? " fix" : busy ? " work" : asked ? " ok" : "");
    state.querySelector("b").textContent = fixing ? (trace.fix === "watching" ? "watching the fix" : "running the fix")
      : busy ? (trace.writing ? "writing the answer" : "working") : asked ? "done" : "ready";
    $("st-turn").textContent = trace.turn ? "turn " + trace.turn + " of " + trace.of : "";
    $("stop").textContent = fixing ? "Stop watching" : "Stop";
    $("stop").title = fixing ? "Ends the watch. The fix stays done." : "";
    var bar = $("st-bar");
    if (bar.childNodes.length !== (trace.turn ? trace.of : 0)) {
      clear(bar);
      for (var i = 0; trace.turn && i < trace.of; i += 1) bar.appendChild(el("i"));
    }
    Array.prototype.forEach.call(bar.childNodes, function (seg, n) { seg.className = n < trace.turn ? "on" : ""; });
    var end = busy ? serverNow() : trace.ended;
    $("st-time").textContent = fixing && trace.fix === "watching" && trace.watchAt
      ? mmss(serverNow() - trace.watchAt) + (trace.watch ? " of " + mmss(trace.watch) : "")
      : trace.asked && end ? mmss(end - trace.asked) + (trace.limit ? " of " + mmss(trace.limit) : "") : "";
    if (turn) {
      var open = 0, count = 0;
      Object.keys(turn.rows).forEach(function (k) {
        var r = turn.rows[k];
        count += 1;
        if (r.done) return;
        open += 1;
        if (busy && r.at) r.took.textContent = secs(serverNow() - r.at) + "\u2026";
      });
      // Only a turn still being worked on can be thinking: when the next question is sent, the page is busy
      // again before its first event arrives, and the answer above it is long finished.
      var thinking = busy && !turn.over && !open && !trace.writing && !trace.fix;
      turn.think.hidden = !thinking;
      if (thinking) {
        turn.think.querySelector(".what").textContent = count ? "Thinking about what to check next" : "Thinking";
        turn.think.querySelector(".took").textContent = trace.last ? secs(serverNow() - trace.last) : "";
      }
    }
    $("st-hint").hidden = !document.querySelector("#talk .step:not(:disabled)");
    if (follow && busy) toBottom();   // the thinking line came or went
  }
  // ---------- fixes ----------
  // A list of labelled lines, as ./ts prints a fix. rows: [label, text or lines, class]; empty ones are left out.
  function kv(rows) {
    var dl = el("dl", "kv");
    rows.forEach(function (r) {
      (Array.isArray(r[1]) ? r[1] : [r[1]]).forEach(function (t, i) {
        if (t === "" || t === null || t === undefined) return;
        dl.appendChild(el("dt", "", i ? "" : r[0]));
        dl.appendChild(el("dd", r[2] || "", t));
      });
    });
    return dl;
  }
  function fixRows(f) {
    return [["Action", f.title], ["Why", f.why], ["Checked", f.checked || []], ["Effect", f.effect],
            ["Undo", f.undo || "none: " + (f.no_undo || "nothing to put back")],
            [f.diff && f.diff.length ? "Writes" : "Command", f.command, "cmdline"]];
  }
  // An edit of a file: its lines, to read before the word. Lines out are red, lines in are green.
  function diffBox(rows) {
    var box = el("div", "diff");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "The edit, line by line");
    rows.forEach(function (row) {
      var head = /^(\+\+\+|---)/.test(row);
      box.appendChild(el("div", head ? "dfile" : row.charAt(0) === "+" ? "din" : row.charAt(0) === "-" ? "dout" : /^@@/.test(row) ? "dat" : "", row || " "));
    });
    return box;
  }
  // An approver opens a fix: the hub looks at the thing again and makes a word for this look. The fix runs
  // only when that word is typed here and sent back; the hub checks it, not this page.
  function reviewFix(what) {   // { n: a prepared fix in this trace } or { undo: the id of a recorded fix }
    if (!chat || busy) return;
    api("POST", "/api/chat/" + chat + "/fix-review", what).then(function (f) {
      var body = el("div", "fixdlg"), type = el("div", "type"), input = el("input");
      body.appendChild(kv(fixRows(f)));
      if (f.diff && f.diff.length) body.appendChild(diffBox(f.diff));
      input.type = "text"; input.id = "fix-word"; input.autocomplete = "off"; input.spellcheck = false;
      input.setAttribute("autocapitalize", "none");
      input.setAttribute("aria-label", "Type the word " + f.word + " to run it");
      type.appendChild(el("span", "", "Type"));
      type.appendChild(el("span", "word", f.word));
      type.appendChild(el("span", "", "to run it:"));
      type.appendChild(input);
      body.appendChild(type);
      body.appendChild(el("div", "small", "Looked at just now; nothing has been changed. It is looked at once more as it runs: if it is not as shown here, nothing is run."
        + (f.diff && f.diff.length ? " An edit writes the file and restarts nothing."
          : f.watch ? " Then it is watched for " + (f.watch < 60 ? f.watch + " s" : Math.round(f.watch / 60) + " min") + ", and you are told whether it held." : "")));
      return dialog({ title: f.back ? "Put this fix back?" : "Run this fix?", body: body,
        buttons: [{ label: f.back ? "Put it back" : "Run fix", cls: "primary", value: true, disabled: true }, { label: "Not now", value: false }],
        setup: function (d) {
          var run = d.buttons[0];
          input.addEventListener("input", function () { run.disabled = input.value.trim().toLowerCase() !== f.word; });
          input.addEventListener("keydown", function (ev) { if (ev.key === "Enter" && !run.disabled) { ev.preventDefault(); run.click(); } });
          input.focus();
        } }).then(function (yes) {
          if (!yes) return;
          show("trace");
          follow = true;
          setBusy(true);
          return api("POST", "/api/chat/" + chat + "/fix-run", { token: f.token, word: input.value })
            .then(poll, function (err) { setBusy(false); failed(err); });
        });
    }).catch(function (err) { tell("This fix can't be run now", err.message); });
  }
  // /fixes: the record, as in ./ts, and the way to put the latest fix on a thing back.
  $("fixes").addEventListener("click", function () {
    api("GET", "/api/fixes").then(function (d) {
      var list = el("div", "fixlist"), box = null;
      if (!d.fixes.length) list.appendChild(el("p", "muted", "No fix has been made yet."));
      d.fixes.forEach(function (f) {
        var row = el("div", "fx"), words = el("div");
        var poor = ["did not help", "new problem", "failed to run"].indexOf(f.outcome) >= 0;
        words.appendChild(el("div", "", clock(f.time) + "  " + f.title + (f.lane ? "  (on " + f.lane + ")" : "")));
        words.appendChild(el("div", "how" + (f.outcome === "fixed" ? " good" : poor ? " poor" : ""),
          "approved by " + f.by + (f.via ? ", through the hub " + f.via : "") + ". " + f.ending + (f.detail ? ": " + f.detail : "") + "."
          + (f.undone ? " Put back by " + (f.undone_by || "someone") + "." : "") + (f.puts_back ? " (This put an earlier fix back.)" : "")));
        row.appendChild(words);
        if (f.can_undo) {
          var u = el("button", "", "Undo");
          u.type = "button";
          u.disabled = busy;
          u.title = busy ? "Wait for this trace to finish" : "Look at what puts this back; it runs only on its word";
          u.addEventListener("click", function () { box.close(false); reviewFix({ undo: f.id }); });
          row.appendChild(u);
        }
        list.appendChild(row);
      });
      dialog({ title: "Fixes", body: list,
        text: d.approver ? "Newest first. Only the latest fix on a thing can be put back, and only a start, a stop or a scale."
          : "Newest first. Your account looks only: the accounts that may run a fix are named in web-approvers.",
        setup: function (c) { box = c; c.buttons[0].focus(); } });
    }).catch(failed);
  });
  function toggleEvidence(row, n) {
    var open = row.out.hidden;
    row.out.hidden = !open;
    row.b.setAttribute("aria-expanded", String(open));
    if (!open || row.loaded) return;
    row.loaded = true;
    row.out.textContent = "Loading...";
    api("GET", "/api/chat/" + chat + "/step/" + n).then(function (d) { row.out.textContent = d.text; })
      .catch(function (err) { row.loaded = false; row.out.textContent = err.message; });
  }
  function send(path, body) {
    if (!chat || busy) return;
    trace.asked = 0; trace.turn = 0; trace.writing = false;   // the status line starts again; the last answer's numbers are over
    setBusy(true);
    api("POST", "/api/chat/" + chat + "/" + path, body || {}).then(poll).catch(function (err) { setBusy(false); failed(err); });
  }
  $("ask-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var q = $("question").value.trim();
    if (!q) return;
    $("question").value = "";
    fitQuestion();
    follow = true;
    toBottom();
    send("ask", { question: q, host: $("host").value });
  });
  $("question").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("ask").click(); }
  });
  function fitQuestion() {   // the prompt is one line that grows with what is typed or pasted
    var q = $("question");
    q.style.height = "auto";
    q.style.height = Math.min(q.scrollHeight, 160) + "px";
  }
  $("question").addEventListener("input", fitQuestion);
  $("stop").addEventListener("click", function () { api("POST", "/api/chat/" + chat + "/stop", {}).catch(failed); });
  $("report").addEventListener("click", function () { send("report"); });
  $("case").addEventListener("click", function () { send("case"); });
  $("new").addEventListener("click", function () {
    dialog({ title: "Start a new trace?", text: "The model forgets this one. The log keeps it.",
      buttons: [{ label: "Start new", cls: "primary", value: true }, { label: "Keep this one", value: false }] })
      .then(function (yes) { if (yes) send("new"); });
  });
  $("context").addEventListener("change", function () {
    api("POST", "/api/chat/" + chat + "/context", { context: $("context").value }).then(function () { poll(); }).catch(failed);
  });
  function offerCase(text) {
    dialog({ title: "Save this case for every host?",
      text: "Later traces search saved cases first. Correct anything that is wrong before saving.",
      input: text,
      buttons: [{ label: "Save case", cls: "primary", value: "input" }, { label: "Drop it", value: null }] })
      .then(function (kept) {
        if (kept) api("POST", "/api/chat/" + chat + "/save-case", { text: kept }).then(poll).catch(failed);
      });
  }
  // An auto-trace from the Map or What changed. Your own trace is kept to come back to.
  function openTrace(id) {
    show("trace");
    if (id !== chat) openChat(id);
  }
  $("back-mine").addEventListener("click", function () {
    var mine = sessionStorage.getItem("mine");
    if (mine && mine !== chat) { openChat(mine); return; }
    sessionStorage.removeItem("chat"); openChat();
  });
  // From the other views: open the trace with a question ready, about the right host.
  function traceThis(question, lane) {
    show("trace");
    if (lane && me.hosts.indexOf(lane) >= 0) $("host").value = lane;
    // A problem on a cluster: trace it on that context, not on whichever one the list shows.
    if (lane && !busy && (me.contexts || []).indexOf(lane) >= 0 && $("context").value !== lane) {
      $("context").value = lane;
      $("context").dispatchEvent(new Event("change"));
    }
    $("question").value = question;
    fitQuestion();
    $("question").focus();
    if (busy) tell("Tracer is still answering", "The question is ready below. Send it when this answer is done, or start a new trace first.");
  }

  // ---------- a small, safe renderer for the model's text ----------
  function inline(text, into) {
    var re = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g, last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) into.appendChild(document.createTextNode(text.slice(last, m.index)));
      var t = m[0];
      if (t.charAt(0) === "`") into.appendChild(el("code", "mono", t.slice(1, -1)));
      else into.appendChild(el("strong", "", t.slice(2, -2)));
      last = m.index + t.length;
    }
    if (last < text.length) into.appendChild(document.createTextNode(text.slice(last)));
  }
  function render(text, into) {
    var lines = text.split("\n"), i = 0, list = null, para = [];
    function flush() {
      if (para.length) {
        var p = el("p", /^\s*[*_]*(likely |root |probable )?(cause|fix)[*_]*\s*:/i.test(para[0]) ? "key" : "");
        inline(para.join("\n"), p); into.appendChild(p); para = [];
      }
      list = null;
    }
    while (i < lines.length) {
      var line = lines[i];
      if (/^\s*```/.test(line)) {
        flush();
        var code = [];
        i += 1;
        while (i < lines.length && !/^\s*```/.test(lines[i])) { code.push(lines[i]); i += 1; }
        into.appendChild(el("pre", "mono", code.join("\n")));
      } else if (/^#{1,4}\s+/.test(line) || /^[A-Z][A-Z ]{3,30}:?$/.test(line.trim())) {
        flush();
        var h = el("h3"); inline(line.replace(/^#{1,4}\s+/, "").replace(/\*\*/g, ""), h); into.appendChild(h);
      } else if (/^\s*([-*]|\d+[.)])\s+/.test(line)) {
        if (para.length) { var keep = list; flush(); list = keep; }
        if (!list) { list = el("ul"); into.appendChild(list); }
        var li = el("li"); inline(line.replace(/^\s*([-*]|\d+[.)])\s+/, ""), li); list.appendChild(li);
      } else if (!line.trim()) {
        flush();
      } else {
        if (para.length && /^\s*[*_]*(likely |root |probable )?(cause|fix)[*_]*\s*:/i.test(line)) flush();
        list = null;
        para.push(line);
      }
      i += 1;
    }
    flush();
  }

  // ================= Map =================
  function pct(a, b) { return b ? Math.round(a / b * 100) : 0; }
  function meter(box, name, value, shown) {   // one group: its name, its bar, its number
    var group = el("span", "mt");
    group.appendChild(el("span", "", name));
    var m = el("span", "meter"), fillBar = el("span", value >= 85 ? "high" : "");
    fillBar.style.width = Math.min(100, Math.max(0, value)) + "%";
    m.appendChild(fillBar);
    group.appendChild(m);
    group.appendChild(el("span", value >= 85 ? "warn" : "", shown));
    box.appendChild(group);
  }
  function laneProblems(name) { return health.problems.filter(function (p) { return p.lane === name; }).length; }
  function drawMap() {
    var h = health;
    // when it was checked is in the top bar; here only why a check failed, or that the first one is running
    $("map-when").textContent = h.failed ? "The last check failed: " + h.failed : h.checked ? "" : "First check is running...";
    $("map-when").className = h.failed ? "warn" : "";
    var hostNames = (h.hosts || []).map(function (x) { return x.name; });
    function brief(p, lead) {   // a problem as its own card says it: without the name the card already carries
      var t = p.text;
      if (lead && t.indexOf(lead) === 0) t = t.slice(lead.length);
      return t.replace(/^(kubernetes \S+|docker|swarm|host): /, "");
    }
    function whys(box, list, lead, cls) {   // what is wrong, on the card itself: two at most, all of them are in open problems
      list.slice(0, 2).forEach(function (p) { box.appendChild(el("div", cls || "why", "▲ " + brief(p, lead))); });
      if (list.length > 2) box.appendChild(el("div", (cls || "why") + " muted", "+ " + (list.length - 2) + " more in open problems"));
    }
    function markOf(c, n) {
      return el("span", "mark " + (n || c.expired || c.paused ? "warn" : c.blind ? "muted" : "okc"),
        n ? "▲ " + n + (n === 1 ? " problem" : " problems") : c.expired ? "login expired" : c.paused ? "paused" : c.blind ? "○ can't see" : "● healthy");
    }
    // Kubernetes: a cluster shows once. Its machines (seen from the Supervisor) and what runs in it (seen with a login
    // to it) are one card, under the vSphere namespace and the Supervisor it belongs to.
    var cl = $("clusters"); clear(cl);
    $("cluster-block").hidden = !h.clusters.length;
    var by = { supervisor: [], namespace: [], vks: [], cluster: [] };
    h.clusters.forEach(function (c) { (by[c.role] || by.cluster).push(c); });
    function tail(c) { return c.name.split("/").pop(); }
    var used = {}, clusterCount = 0;
    function insideOf(v) {   // the login to this very cluster; not guessed when two clusters share the name
      var t = tail(v);
      if (by.vks.filter(function (x) { return tail(x) === t; }).length !== 1) return null;
      return by.cluster.filter(function (x) { return x.name === t || x.name.slice(-t.length - 1) === "." + t; })[0] || null;
    }
    function spacesRow(card, c) {   // pods per namespace: select one to see its pods; system ones fold away
      if (!c.spaces || !c.spaces.length) return;
      var sp = el("div", "spaces"), sysPods = 0, sysSpaces = 0, all = !!showSystem[c.name];
      sp.setAttribute("aria-label", "Pods per namespace");
      c.spaces.forEach(function (s) {
        var system = SYSTEM.test(s.name) && !s.problems;
        if (system) { sysPods += s.pods; sysSpaces += 1; }
        if (system && !all) return;
        var b = el("button", s.problems ? "hot" : "", s.name + " " + s.pods + (s.problems ? " ▲" + s.problems : ""));
        b.type = "button";
        b.title = "Show the " + s.pods + " pods in namespace " + s.name + (s.problems ? ", " + s.problems + " need a look" : "");
        b.setAttribute("aria-pressed", String(!!space && space.cluster === c.name && space.namespace === s.name));
        b.addEventListener("click", function () { openSpace(c.name, s.name); });
        sp.appendChild(b);
      });
      if (sysSpaces) {
        var t = el("button", "sys", all ? "Hide system namespaces"
          : "+ " + sysPods + " system pods in " + sysSpaces + (sysSpaces === 1 ? " namespace" : " namespaces"));
        t.type = "button";
        t.title = "kube-system, vmware-system-*, tkg-system and the like: run by Kubernetes and VMware, not your apps";
        t.addEventListener("click", function () { showSystem[c.name] = !all; drawMap(); });
        sp.appendChild(t);
      }
      if (c.more_spaces) sp.appendChild(el("span", "muted", "+" + c.more_spaces + " more"));
      card.appendChild(sp);
    }
    function clusterCard(v, inside) {   // v: the VKS cluster as its Supervisor sees it; inside: the login to it; either may be missing
      clusterCount += 1;
      if (inside) used[inside.name] = true;
      var n = (v ? v.problems : 0) + (inside ? inside.problems : 0);
      var state = { expired: !!(inside && inside.expired), paused: !!(v && v.paused), blind: !!(inside && inside.blind) };
      var card = el("div", "mrow" + (n ? " hot" : ""));
      var head = el("div", "head");
      head.appendChild(el("span", "kind k", "cluster"));
      head.appendChild(el("span", "name", v ? tail(v) : inside.name));
      head.appendChild(markOf(state, n));
      card.appendChild(head);
      var parts = [];   // each side in a few words: how many need a look is the mark's to say, and what they are comes under it
      if (v) parts.push(/^\d+ of \d+ machines/.test(v.line) ? v.line.split(";")[0] : v.line.replace(/^paused: /, ""));
      if (inside) parts.push(inside.expired ? "run ./ts login on the hub to look inside"
        : /^\d+ nodes?,/.test(inside.line) ? inside.line.split(";")[0].replace(/ in all namespaces$/, "") : inside.line);
      else parts.push("no login to look inside it");
      card.appendChild(el("div", "line", parts.join(" \u00b7 ")));
      whys(card, h.problems.filter(function (p) {
        return (inside && p.lane === inside.name) || (v && p.lane === v.context && p.text.indexOf("VKS cluster " + v.name + ":") === 0);
      }), v ? "VKS cluster " + v.name + ": " : "");
      if (inside && endsSoon(inside)) card.appendChild(el("span", "warn", "login ends in " + until(inside.expires) + ": ./ts login renews it"));
      if (inside) spacesRow(card, inside);
      return card;
    }
    function groupRow(c, what, sub) {   // a Supervisor, or a vSphere namespace on one: a line, with the clusters under it
      var row = el("div", "grp" + (sub ? " sub" : ""));
      if (sub) row.appendChild(el("span", "muted", "\u203a"));
      row.appendChild(el("span", "name", c.name));
      var line = c.expired ? "run ./ts login on the hub"
        : c.line.replace(/^vSphere namespace [^:]+: /, "").replace(/^\d+ VKS cluster\(s\)(?: \([^)]*\))?,\s*/, "")
          .replace(/; this login sees only its vSphere namespaces, each on its own card$/, "").replace(/; \d+ need a look$/, "");
      row.appendChild(el("span", "line", what + " \u00b7 " + line));
      row.appendChild(markOf(c, c.problems));
      cl.appendChild(row);
      var box = el("div", "grp-why");
      whys(box, h.problems.filter(function (p) { return p.lane === c.name && p.text.indexOf("VKS cluster ") !== 0; }), "", "grp-line");
      if (endsSoon(c)) box.appendChild(el("div", "warn", "login ends in " + until(c.expires) + ": ./ts login renews it"));
      if (box.firstChild) cl.appendChild(box);
    }
    function clustersOf(context, top) {   // the VKS clusters one login lists, each a card
      var kids = by.vks.filter(function (v) { return v.context === context; });
      if (!kids.length) return;
      var tree = el("div", "tree" + (top ? " top" : ""));
      kids.forEach(function (v) { v.drawn = true; tree.appendChild(clusterCard(v, insideOf(v))); });
      cl.appendChild(tree);
    }
    function namespaceBlock(ns, sub) { groupRow(ns, "vSphere namespace", sub); clustersOf(ns.name, false); }
    by.supervisor.forEach(function (sup) {
      groupRow(sup, "Supervisor", false);
      clustersOf(sup.name, false);
      by.namespace.filter(function (ns) { return ns.parent === sup.name; }).forEach(function (ns) { ns.drawn = true; namespaceBlock(ns, true); });
    });
    by.namespace.filter(function (ns) { return !ns.drawn; }).forEach(function (ns) { namespaceBlock(ns, false); });
    var loose = by.vks.filter(function (v) { return !v.drawn; }).map(function (v) { return clusterCard(v, insideOf(v)); })
      .concat(by.cluster.filter(function (c) { return !used[c.name]; }).map(function (c) { return clusterCard(null, c); }));
    if (loose.length) {   // clusters with no Supervisor in sight: any Kubernetes that is not VKS, or a login to the cluster alone
      if (cl.firstChild) cl.appendChild(el("div", "grp-note", "other clusters"));
      var rest = el("div", "tree top");
      loose.forEach(function (card) { rest.appendChild(card); });
      cl.appendChild(rest);
    }
    // hosts
    var hc = $("hostcards"); clear(hc);
    var boxes = 0;
    (h.hosts || []).forEach(function (host) {
      var mine = h.problems.filter(function (p) { return p.lane === host.name; }), n = mine.length, list = host.containers || [];
      boxes += list.length;
      var card = el("div", "mrow" + (n || host.error ? " hot" : ""));
      var head = el("div", "head");
      head.appendChild(el("span", "kind", "host"));
      var who = el("button", "name hostname", host.name);   // the host's name opens the list of all its containers
      who.type = "button";
      who.title = "List all containers on " + host.name;
      who.setAttribute("aria-pressed", String(hostOpen === host.name));
      who.addEventListener("click", function () { openHost(host.name); });
      head.appendChild(who);
      if (host.role) head.appendChild(el("span", "role", host.role));
      head.appendChild(el("span", "mark " + (n || host.error ? "warn" : "okc"), n ? "▲ " + n + (n === 1 ? " problem" : " problems") : host.error ? "▲ not answering" : "● healthy"));
      card.appendChild(head);
      if (host.error) card.appendChild(el("div", "why", host.error));
      if (list.length) {
        var sq = el("div", "squares");
        sq.setAttribute("aria-label", list.length + " containers");
        list.forEach(function (c) {
          var b = el("button", c.state);
          b.type = "button";
          b.title = c.name + ": " + (c.status || c.state);
          b.setAttribute("aria-label", c.name + ": " + (c.status || c.state));
          b.setAttribute("aria-pressed", String(!!chosen && chosen.host === host.name && chosen.c.name === c.name));
          b.addEventListener("click", function () { openContainer(host.name, c); });
          sq.appendChild(b);
        });
        card.appendChild(sq);
        var running = list.filter(function (c) { return c.state === "running"; }).length;
        var all = el("button", "listlink", running + " of " + list.length + " containers running \u00b7 list them");
        all.type = "button";
        all.setAttribute("aria-pressed", String(hostOpen === host.name));
        all.addEventListener("click", function () { openHost(host.name); });
        card.appendChild(all);
      }
      if (!host.error) whys(card, mine, host.name + " ");   // a host that does not answer has said why above
      var m = el("div", "meters");
      if (host.load !== null && host.load !== undefined) meter(m, "load", pct(host.load, host.cpus || 1), host.load.toFixed(1));
      if (host.memory) { var mp = pct(host.memory[0], host.memory[1]); meter(m, "mem", mp, mp + "%"); }
      if (host.disks && host.disks.length) {
        var worst = host.disks.slice().sort(function (a, b) { return b[0] - a[0]; })[0];
        meter(m, "disk", worst[0], worst[0] + "%");
        m.lastChild.title = "Fullest: " + worst[1];
      }
      if (m.firstChild) card.appendChild(m);
      hc.appendChild(card);
    });
    // the counts: once in the head line, and each lane's own with how many of its things need a look
    var hostCount = hostNames.length, supCount = by.supervisor.length;
    var hostTrouble = h.problems.filter(function (p) { return hostNames.indexOf(p.lane) >= 0; }).length, kubeTrouble = h.problems.length - hostTrouble;
    var hostWords = hostCount + (hostCount === 1 ? " host, " : " hosts, ") + boxes + (boxes === 1 ? " container" : " containers");
    var kubeWords = clusterCount + (clusterCount === 1 ? " cluster" : " clusters") + (supCount ? " on " + supCount + (supCount === 1 ? " supervisor" : " supervisors") : "");
    function look(n) { return n ? "▲ " + n + (n === 1 ? " needs a look" : " need a look") : ""; }
    $("map-sum").textContent = hostWords + (h.clusters.length ? " \u00b7 " + kubeWords : "");
    $("host-sum").textContent = look(hostTrouble);   // the totals are in the head line, once
    $("host-sum").className = $("kube-sum").className = "warn";
    $("kube-sum").textContent = look(kubeTrouble);
    // problems: a line each, what is known about it under it, then what can be done
    var n = h.problems.length;
    $("problem-count").textContent = n ? n : "none";
    $("problem-count").className = n ? "warn" : "muted";
    var pl = $("problems"); clear(pl);
    if (!n) pl.appendChild(el("p", "muted", h.checked ? "Nothing needs a look." : ""));
    h.problems.forEach(function (p) {
      var row = el("div", "prob" + (Date.now() / 1000 - p.since < 86400 && !p.known ? " hot" : ""));
      var top = el("div", "pline");
      top.appendChild(el("span", "pm", "\u25b2"));
      top.appendChild(el("span", "", p.text));
      row.appendChild(top);
      row.appendChild(el("div", "psub muted", (p.lane ? p.lane + " · " : "") + (p.known ? "already open when the page started"
        : p.early ? "already there when the watch started, " + ago(p.since) + " ago" : "open for " + ago(p.since))));
      if (p.link) row.appendChild(el("div", "psub linkline" + (p.link.strength === "maybe" ? " maybe" : ""), "← " + linkText(p.link)));
      var t = p.trace;
      if (t) {
        row.appendChild(el("div", "psub traceline", {
          waiting: "Auto-trace waiting for its turn…", running: "Auto-trace running…",
          done: (t.cause ? "Traced, likely: " + short(t.cause, 140) : "Traced: no cause found")
            + (t.prepared ? " \u00b7 Fix prepared, not run: " + short(t.prepared, 90) : ""),
          limit: "Not traced: " + t.most + " auto-traces already this hour", failed: "Auto-trace failed: " + (t.why || "")
        }[t.state] || ""));
      }
      var acts = el("div", "pacts");
      if (t && t.id) {
        var o = el("button", "cmd" + (t.prepared ? " fixcmd" : ""), t.state !== "done" ? "/watch-it" : t.prepared ? "/open-the-fix" : "/open-trace");
        o.type = "button";
        o.title = t.state !== "done" ? "Open the trace Tracer is running on this" : t.prepared ? "Open the trace: the fix it prepared is at the end" : "Open the trace Tracer made of this";
        o.addEventListener("click", function () { openTrace(t.id); });
        acts.appendChild(o);
      }
      var b = el("button", "cmd", "/trace-this");
      b.type = "button";
      b.title = "Start a trace about this problem";
      b.addEventListener("click", function () { traceThis("Why: " + p.text + "?", p.lane); });
      acts.appendChild(b);
      row.appendChild(acts);
      pl.appendChild(row);
    });
    if (hostOpen) drawHost();   // the list of a host's containers follows the Map
  }
  // ---- log lines: short time, wrapped message, errors in red, warnings in orange ----
  var LOGTIME = /^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)\S*\s?(.*)$/;
  var LEVEL_ERR = /\b(ERROR|ERR|FATAL|CRITICAL|PANIC|SEVERE|EXCEPTION|Traceback)\b/;
  var LEVEL_WRN = /\b(WARN|WARNING)\b/;
  var CONT = /^(\s+\S|at |Caused by|\.\.\. \d+ more)/;
  // one log box: its text, its Errors only and Wrap buttons (containers use "ct", pods "pd")
  function logBox(prefix) {
    var lb = { text: "", errorsOnly: false };
    lb.draw = function () {
      var box = $(prefix + "-logs"); clear(box);
      var shown = 0, keep = false, last = "";
      lb.text.split("\n").forEach(function (raw) {
        if (!raw) return;
        var m = LOGTIME.exec(raw), date = m ? m[1] + " " + m[2] + " UTC" : "", t = m ? m[2] : "", msg = m ? m[3] : raw;
        var more = CONT.test(msg);
        var kind = LEVEL_ERR.test(msg.slice(0, 200)) ? "err" : LEVEL_WRN.test(msg.slice(0, 200)) ? "wrn" : "";
        if (more && !kind) kind = last;      // a stack trace line belongs to the line above it
        if (!more) last = kind;
        keep = more ? keep : !!kind;
        if (lb.errorsOnly && !keep) return;
        var row = el("div", "ll" + (kind ? " " + kind : "") + (more ? " more" : ""));
        var ts = el("span", "t", more ? "" : t);
        if (date && !more) ts.title = date;
        row.appendChild(ts); row.appendChild(el("span", "m", more ? msg.replace(/^\s+/, "") : msg));   // the row indents it
        box.appendChild(row); shown++;
      });
      if (!shown) box.appendChild(el("span", "muted", lb.errorsOnly ? "No errors or warnings in these lines." : "(no log lines)"));
      box.scrollTop = box.scrollHeight;   // newest at the bottom, in view
    };
    lb.set = function (text) { lb.text = text || ""; lb.draw(); };
    lb.say = function (text, cls) { lb.text = ""; var box = $(prefix + "-logs"); clear(box); box.appendChild(el("span", cls || "muted", text)); };
    $(prefix + "-errors").addEventListener("click", function () {
      lb.errorsOnly = !lb.errorsOnly; this.setAttribute("aria-pressed", String(lb.errorsOnly)); lb.draw();
    });
    $(prefix + "-wrap").addEventListener("click", function () {
      var on = this.getAttribute("aria-pressed") !== "true";
      this.setAttribute("aria-pressed", String(on)); $(prefix + "-logs").classList.toggle("nowrap", !on);
    });
    return lb;
  }
  var ctLog = logBox("ct"), pdLog = logBox("pd");

  // the side panel shows one thing at a time: problems, a host's containers, a container, a namespace's pods, or one pod
  var PANES = ["problems", "host", "container", "space", "pod"];
  function pane(name) {
    PANES.forEach(function (p) { $(p + "-pane").hidden = p !== name; });
    $("map-side").classList.toggle("wide", name !== "problems");
    if (name !== "space" && name !== "pod") space = null;
    if (name !== "container") chosen = null;
    if (name !== "host" && name !== "container") hostOpen = null;
    if (name !== "problems" && stacked()) $("map-side").scrollIntoView({ block: "start" });
  }

  // ---- a host: all its containers, those that need a look first; the Map already holds them ----
  function openHost(name) {
    if (hostOpen !== name) $("hp-find").value = "";
    pane("host");
    hostOpen = name;
    hostDrawn = "";
    drawMap();   // marks the host's name as open, and draws the list
  }
  function drawHost() {
    if (!hostOpen || !health) return;
    var host = (health.hosts || []).filter(function (h) { return h.name === hostOpen; })[0];
    var all = host && host.containers || [], find = $("hp-find").value.trim().toLowerCase();
    var key = JSON.stringify([hostOpen, find, host ? host.error : "gone", all.map(function (c) { return [c.name, c.state, c.status, c.restarts]; })]);
    if (key === hostDrawn) return;   // nothing moved: leave the list, and where the reader is in it, alone
    hostDrawn = key;
    var down = all.filter(function (c) { return c.state !== "running"; }).length;
    $("hp-where").textContent = "host" + (host && host.role ? ", " + host.role : "");
    $("hp-name").textContent = hostOpen;
    $("hp-count").textContent = down ? "\u25b2 " + down : "";
    $("hp-sub").className = !host || host.error ? "warn" : "muted";
    $("hp-sub").textContent = !host ? "This host is no longer on the Map." : host.error ? host.error
      : all.length + (all.length === 1 ? " container, " : " containers, ") + (all.length - down) + " running"
        + (down ? "; those that need a look come first" : "");
    var list = $("hp-list");
    clear(list);
    var rows = all.filter(function (c) {
      var text = (c.name + " " + (c.image || "") + " " + (c.status || "") + " " + c.state).toLowerCase();
      return !find || find.split(/\s+/).every(function (w) { return text.indexOf(w) >= 0; });
    });
    if (host && !host.error && !rows.length) list.appendChild(el("p", "muted", all.length ? "Nothing matches." : "No containers on this host."));
    rows.forEach(function (c) {
      var bad = c.state !== "running";
      var b = el("button", "pod" + (bad ? " hot" : ""));
      b.type = "button";
      b.appendChild(el("i", "sq " + (c.state === "running" ? "running" : c.state === "restarting" || c.state === "unhealthy" ? "restarting" : "exited")));
      var words = el("span");
      words.appendChild(el("span", "n", c.name));
      words.appendChild(el("span", "small " + (bad ? "warn" : "muted"),
        (c.status || c.state) + (c.restarts ? " \u00b7 " + c.restarts + " \u21bb" : "") + (c.image ? " \u00b7 " + c.image : "")));
      b.appendChild(words);
      b.setAttribute("aria-label", c.name + ": " + (c.status || c.state));
      b.addEventListener("click", function () { openContainer(hostOpen, c); });
      list.appendChild(b);
    });
  }
  $("hp-find").addEventListener("input", drawHost);
  $("hp-close").addEventListener("click", function () { pane("problems"); drawMap(); });

  function openContainer(host, c) {
    var from = hostOpen === host ? host : null;   // opened from that host's list: Back returns to it
    pane("container");
    hostOpen = from;
    $("ct-close").textContent = from ? "/back-to-" + from : "/back-to-problems";
    chosen = { host: host, c: c };
    $("ct-where").textContent = host + " · container";
    $("ct-name").textContent = c.name;
    $("ct-status").textContent = c.status || c.state;
    $("ct-status").className = c.state === "running" ? "okc" : "warn";
    $("ct-image").textContent = c.image || "?";
    $("ct-restarts").textContent = String(c.restarts || 0);
    $("ct-started").textContent = c.started ? c.started.replace("T", " ").slice(0, 16) + " UTC" : "?";
    ctLog.say("Loading...");
    clear($("ct-changes"));
    $("ct-changes").appendChild(el("p", "muted", "Loading..."));
    drawMap();
    api("GET", "/api/container?host=" + encodeURIComponent(host) + "&name=" + encodeURIComponent(c.name)).then(function (d) {
      if (!chosen || chosen.c.name !== c.name) return;
      ctLog.set(d.logs);
      var box = $("ct-changes"); clear(box);
      if (!d.changes.length) box.appendChild(el("p", "muted", "Nothing recorded."));
      d.changes.forEach(function (e) {
        var p = el("p"); p.appendChild(el("span", "muted mono", clock(e.time) + "  ")); p.appendChild(document.createTextNode(e.text)); box.appendChild(p);
      });
    }).catch(function (err) { ctLog.say(err.message, "warn"); clear($("ct-changes")); });
  }
  $("ct-close").addEventListener("click", function () {
    if (hostOpen) { openHost(hostOpen); return; }
    pane("problems"); drawMap();
  });
  $("ct-trace").addEventListener("click", function () {
    if (!chosen) return;
    traceThis("Container " + chosen.c.name + " on " + chosen.host + " is " + (chosen.c.status || chosen.c.state) + ". What is wrong with it?", chosen.host);
  });

  // ================= Pods: a namespace's pods, then one pod =================
  function openSpace(cluster, namespace) {
    pane("space");
    space = { cluster: cluster, namespace: namespace, data: null };
    $("sp-where").textContent = cluster + " · namespace";
    $("sp-name").textContent = namespace;
    $("sp-count").textContent = "";
    $("sp-sub").textContent = "Loading...";
    clear($("sp-list"));
    drawMap();
    loadSpace();
  }
  function loadSpace() {
    if (!space) return;
    var want = space;
    spaceAt = Date.now();
    api("GET", "/api/pods?cluster=" + encodeURIComponent(want.cluster) + "&namespace=" + encodeURIComponent(want.namespace)).then(function (d) {
      if (space !== want) return;
      want.data = d; drawSpace();
    }).catch(function (err) { if (space === want) { $("sp-sub").textContent = err.message; $("sp-sub").className = "warn"; } });
  }
  function drawSpace() {
    var d = space && space.data;
    if (!d) return;
    var bad = d.workloads.reduce(function (n, g) { return n + g.trouble; }, 0);
    $("sp-count").textContent = bad ? "▲ " + bad : "";
    $("sp-sub").className = "muted";
    $("sp-sub").textContent = d.count + (d.count === 1 ? " pod" : " pods") + " in " + d.workloads.length
      + (d.workloads.length === 1 ? " workload" : " workloads") + (bad ? "; those that need a look come first" : "");
    var list = $("sp-list"); clear(list);
    if (!d.count) list.appendChild(el("p", "muted", "No pods in this namespace."));
    d.workloads.forEach(function (g) {
      var box = el("div", "wl"), head = el("div", "wlhead"), who = el("span");
      who.appendChild(document.createTextNode(g.kind + " ")); who.appendChild(el("b", "", g.name));
      head.appendChild(who);
      head.appendChild(el("span", g.ready === g.pods.length ? "okc" : "warn", g.ready + " of " + g.pods.length + " ready"));
      box.appendChild(head);
      g.pods.forEach(function (p) {
        var cls = p.trouble ? "hot" : p.left_over ? "old" : "";
        var b = el("button", "pod" + (cls ? " " + cls : "")); b.type = "button";
        b.appendChild(el("i", "sq " + (p.trouble ? "restarting" : p.ready || p.state === "Succeeded" ? "running" : "exited")));
        var words = el("span");
        words.appendChild(el("span", "n", p.name));
        var note = p.trouble ? p.trouble : p.left_over ? p.state + " · left over, not a problem" : p.state + " · " + p.restarts + " ↻"
          + (p.restarts && p.last_restart ? " · last " + ago(p.last_restart) + " ago" : "");
        words.appendChild(el("span", "small " + (p.trouble ? "warn" : "muted"), note));
        b.appendChild(words);
        b.setAttribute("aria-label", p.name + ": " + note);
        b.addEventListener("click", function () { openPod(space.cluster, space.namespace, p.name, false); });
        box.appendChild(b);
      });
      list.appendChild(box);
    });
  }
  function openPod(cluster, namespace, name, previous) {
    var back = space;
    pane("pod");
    space = back;   // keep the namespace, to go back to
    podOpen = { cluster: cluster, namespace: namespace, name: name, previous: previous };
    $("pd-where").textContent = cluster + " · " + namespace;
    $("pd-back").textContent = "/back-to-" + namespace;
    $("pd-name").textContent = name;
    $("pd-status").textContent = "Loading..."; $("pd-status").className = "muted";
    $("pd-now").setAttribute("aria-pressed", String(!previous));
    $("pd-prev").setAttribute("aria-pressed", String(!!previous));
    ["pd-image", "pd-node", "pd-started", "pd-restarts"].forEach(function (id) { $(id).textContent = ""; });
    $("pd-trace-note").textContent = "Starts a trace about this pod in cluster " + cluster + ".";
    pdLog.say("Loading...");
    var want = podOpen;
    api("GET", "/api/pod?cluster=" + encodeURIComponent(cluster) + "&namespace=" + encodeURIComponent(namespace)
        + "&name=" + encodeURIComponent(name) + (previous ? "&previous=1" : "")).then(function (d) {
      if (podOpen !== want) return;
      want.state = d.trouble || d.state;
      $("pd-status").textContent = (d.trouble || d.state) + (d.exit_code !== null && d.exit_code !== undefined && d.restarts ? " (last exit code " + d.exit_code + ")" : "");
      $("pd-status").className = d.trouble ? "warn" : "okc";
      $("pd-image").textContent = d.images.join(", ") || "?";
      $("pd-node").textContent = d.node || "?";
      $("pd-started").textContent = d.started ? d.started.replace("T", " ").slice(0, 16) + " UTC (" + ago(Date.parse(d.started) / 1000) + " ago)" : "?";
      $("pd-restarts").textContent = String(d.restarts);
      pdLog.set(d.logs);
    }).catch(function (err) {
      if (podOpen !== want) return;
      $("pd-status").textContent = ""; pdLog.say(err.message, "warn");
    });
  }
  $("sp-close").addEventListener("click", function () { pane("problems"); drawMap(); });
  $("pd-back").addEventListener("click", function () {
    var back = space; podOpen = null;
    if (back) { pane("space"); space = back; drawSpace(); loadSpace(); } else pane("problems");
    drawMap();
  });
  $("pd-now").addEventListener("click", function () { if (podOpen) openPod(podOpen.cluster, podOpen.namespace, podOpen.name, false); });
  $("pd-prev").addEventListener("click", function () { if (podOpen) openPod(podOpen.cluster, podOpen.namespace, podOpen.name, true); });
  $("pd-trace").addEventListener("click", function () {
    if (!podOpen) return;
    traceThis("Pod " + podOpen.namespace + "/" + podOpen.name + " in cluster " + podOpen.cluster + " is "
      + (podOpen.state || "not right") + ". What is wrong with it?", podOpen.cluster);
  });

  // ================= What changed =================
  function loadChanges() {
    each("[data-hours]", function (b) { b.setAttribute("aria-pressed", String(Number(b.dataset.hours) === hours)); });
    $("changes-note").textContent = "Loading...";
    api("GET", "/api/changes?hours=" + hours).then(function (d) { changes = d; picked = {}; riverFresh = true; drawChanges(); })
      .catch(function (err) { $("changes-note").textContent = err.message; });
  }
  function key(e) { return e.time + "|" + e.lane + "|" + e.text; }
  function where(t, d) { return (t - d.since) / (d.now - d.since) * 100; }
  function drawChanges() {
    var d = changes, find = $("changes-find").value.trim().toLowerCase();
    var shown = d.events.filter(function (e) { return !find || (e.text + " " + e.where + " " + e.lane).toLowerCase().indexOf(find) >= 0; });
    var lanes = d.lanes.slice();
    shown.forEach(function (e) { if (e.lane && lanes.indexOf(e.lane) < 0) lanes.push(e.lane); });
    var river = $("river"), keptLeft = river.scrollLeft;
    clear(river);
    var grid = el("div", "river-grid");
    var times = el("div", "times");
    for (var i = 0; i <= 6; i += 1) times.appendChild(el("span", "", i === 6 ? "now" : clock(d.since + (d.now - d.since) * i / 6)));
    $("changes-span").textContent = clock(d.since) + " to now";
    var tracks = {};
    lanes.forEach(function (lane) {
      grid.appendChild(el("span", "lane-name", lane));
      var track = el("div", "track");
      var spans = (d.coverage || {})[lane];
      if (spans) { // hatch the stretches with no record
        var at = d.since;
        spans.concat([[d.now, d.now]]).forEach(function (s) {
          if (s[0] - at > (d.now - d.since) / 100) {
            var off = el("span", "off");
            off.style.left = Math.max(0, where(at, d)) + "%";
            off.style.width = Math.max(0, where(s[0], d) - where(at, d)) + "%";
            off.title = "Not recording " + clock(at) + " to " + clock(s[0]);
            track.appendChild(off);
          }
          at = Math.max(at, s[1]);
        });
      }
      tracks[lane] = track;
      grid.appendChild(track);
    });
    grid.appendChild(el("span"));   // the times run under the lanes
    grid.appendChild(times);
    river.appendChild(grid);
    river.scrollLeft = riverFresh ? river.scrollWidth : keptLeft;   // newest first in view; a pick must not move it
    riverFresh = false;
    shown.forEach(function (e) {  // a line from the change to the problem it may explain
      if (e.kind !== "problem" || !e.link || !tracks[e.lane]) return;
      var a = Math.max(0, where(e.link.time, d)), b = Math.min(100, where(e.time, d));
      var j = el("span", "joint" + (e.link.strength === "maybe" ? " maybe" : ""));
      j.style.left = Math.min(a, b) + "%"; j.style.width = Math.max(0.3, Math.abs(b - a)) + "%";
      tracks[e.lane].appendChild(j);
    });
    shown.slice().reverse().forEach(function (e) {
      var track = tracks[e.lane] || tracks[lanes[0]];
      var k = key(e);
      var b = el("button", "mk " + ({ problem: "problem", cleared: "cleared", cluster: "cluster", traced: "traced" }[e.kind] || "change"));
      b.type = "button";
      b.style.left = Math.min(99.5, Math.max(0.5, where(e.time, d))) + "%";
      b.title = clock(e.time) + " " + e.lane + ": " + e.text;
      b.setAttribute("aria-label", b.title);
      b.setAttribute("aria-pressed", String(!!picked[k]));
      b.addEventListener("click", function () { pick(e); });
      track.appendChild(b);
    });
    // the same entries as lines: [x] picks one to trace with others; an auto-trace opens
    var list = $("changes"); clear(list);
    var GLYPH = { problem: "\u25b2", cleared: "\u25cf", traced: "\u25c7" };
    var SAYS = { problem: "a problem starts", cleared: "ok again", cluster: "the cluster's own record", change: "a change", traced: "auto-trace done" };
    list.classList.toggle("dated", shown.some(function (e) { return clock(e.time).length > 5; }));   // dates need a wider column
    shown.forEach(function (e) {
      var k = key(e), opens = e.kind === "traced" && e.id;
      var row = el("button", "cl " + (SAYS[e.kind] ? e.kind : "change"));
      row.type = "button";
      row.setAttribute("aria-pressed", String(!!picked[k]));
      row.title = opens ? "Open this trace" : picked[k] ? "Picked: select again to drop it" : "Pick it, to trace it with others";
      row.appendChild(el("span", "pk", opens ? "\u2192" : picked[k] ? "[x]" : "[ ]"));
      row.appendChild(el("span", "tm", clock(e.time)));
      row.appendChild(el("span", "ln", e.lane || ""));
      var glyph = el("span", "gl", GLYPH[e.kind] || "\u25c6");
      glyph.title = SAYS[e.kind] || e.kind;
      row.appendChild(glyph);
      var what = el("span", "tx", e.text);
      if (e.link) what.appendChild(el("span", "linkline" + (e.link.strength === "maybe" ? " maybe" : ""), "← " + linkText(e.link)));
      row.appendChild(what);
      row.addEventListener("click", function () { if (opens) openTrace(e.id); else pick(e); });
      list.appendChild(row);
    });
    if (!shown.length) list.appendChild(el("p", "muted", find ? "Nothing in this period matches." : "Nothing changed in this period."));
    var problems = shown.filter(function (e) { return e.kind === "problem"; }).length;
    $("changes-note").textContent = shown.length + (shown.length === 1 ? " entry" : " entries")
      + (problems ? " \u00b7 " + problems + (problems === 1 ? " problem" : " problems") : "");
    var n = Object.keys(picked).length;
    $("picked-bar").hidden = !n;
    $("picked-state").className = "st-state" + (n ? " on" : "");
    $("picked-count").textContent = n ? n + " picked" : "none picked";
    $("picked-state").title = n ? "Picked: " + Object.keys(picked).map(function (k) { return clock(picked[k].time); }).join(", ") : "";
  }
  function pick(e) {
    var k = key(e);
    if (picked[k]) delete picked[k]; else picked[k] = e;
    drawChanges();
  }
  $("picked-clear").addEventListener("click", function () { picked = {}; drawChanges(); });
  $("picked-trace").addEventListener("click", function () {
    var rows = Object.keys(picked).map(function (k) { return picked[k]; }).sort(function (a, b) { return a.time - b.time; });
    var hostsSeen = rows.map(function (e) { return e.lane; }).filter(function (h, i, a) { return me.hosts.indexOf(h) >= 0 && a.indexOf(h) === i; });
    traceThis("These happened:\n" + rows.map(function (e) { return "- " + clock(e.time) + " on " + (e.lane || "?") + ": " + e.text; }).join("\n")
      + "\nAre they connected, and did a change cause a problem?", hostsSeen.length === 1 ? hostsSeen[0] : "");
  });
  each("[data-hours]", function (b) { b.addEventListener("click", function () { hours = Number(b.dataset.hours); loadChanges(); }); });
  $("changes-find").addEventListener("input", function () { if (changes) drawChanges(); });

  // ================= Top bar: status on every view =================
  // Late: no round ended for three intervals, and at least two minutes (a round on many clusters takes a while).
  function late(h) { return !h || !h.checked || Date.now() / 1000 - h.checked > Math.max(120, 3 * (h.every || 20)); }
  function drawTop(unreachable) {
    var h = health, pill = $("status-pill");
    if (!h) { pill.hidden = true; return; }
    pill.hidden = false; clear(pill);
    var n = h.problems.length, state = $("map-state");
    if (unreachable || h.failed) {
      pill.className = "pill bad"; pill.appendChild(el("span", "", "▲ checks failing"));
      state.className = "st-state bad"; state.querySelector("b").textContent = unreachable ? "the hub does not answer" : "checks failing";
    } else if (n) {
      pill.className = "pill bad"; pill.appendChild(el("span", "", "▲")); pill.appendChild(el("b", "", String(n)));
      pill.appendChild(el("span", "pw", "need" + (n === 1 ? "s" : "") + " a look"));
      state.className = "st-state bad"; state.querySelector("b").textContent = n + " need" + (n === 1 ? "s" : "") + " a look";
    } else {
      pill.className = "pill good"; pill.appendChild(el("span", "", "●")); pill.appendChild(el("b", "", "All clear"));
      state.className = "st-state ok"; state.querySelector("b").textContent = "all clear";
    }
    $("map-checked").textContent = h.checked ? "checked " + ago(h.checked) + " ago \u00b7 every " + (h.every || 20) + " s" : "";
    $("map-checked").className = late(h) ? "warn" : "";
    var ending = (h.clusters || []).filter(endsSoon).sort(function (a, b) { return a.expires - b.expires; });
    $("top-login").hidden = !ending.length;
    if (ending.length) {
      $("top-login").textContent = (ending.length === 1 ? "1 login ends" : ending.length + " logins end") + " in " + until(ending[0].expires);
      $("top-login").title = ending.map(function (c) { return c.name; }).join(", ") + ": run ./ts login on the hub to renew";
    }
    $("top-checked").textContent = h.checked ? "checked " + ago(h.checked) + " ago" : "";
    $("top-checked").className = "muted small checked-note" + (late(h) ? " late" : "");
    var running = h.problems.filter(function (p) { return p.trace && (p.trace.state === "running" || p.trace.state === "waiting"); }).length + (busy ? 1 : 0);
    $("trace-live").hidden = !running;
    $("trace-live").querySelector("b").textContent = running;
  }
  $("status-pill").addEventListener("click", function () { show("map"); });

  // ================= Wall screen =================
  var feed = null, feedAt = 0, peekTimer = null;
  function drawWall() {
    if (!health || !me) return;
    var h = health, n = h.problems.length;
    $("wall-state").className = "state " + (h.failed ? "bad" : n ? "bad" : "good");
    $("wall-words").textContent = h.failed ? "Checks are failing" : n ? n + " need" + (n === 1 ? "s" : "") + " a look" : "All clear";
    $("wall-checked").textContent = (h.checked ? "checked " + ago(h.checked) + " ago" : "not checked yet") + (late(h) ? " · checks have stopped" : "");
    $("wall-checked").className = late(h) ? "late" : "";
    tick();
    // Kubernetes: the clusters themselves; logins (Supervisor, vSphere namespace) only when they need you
    var k = $("wall-k8s"); clear(k);
    var shown = 0, quiet = 0;
    (h.clusters || []).forEach(function (c) {
      var wants = c.role === "vks" || c.role === "cluster" || c.role === "" || c.problems || c.expired;
      if (!wants) { quiet += 1; return; }
      shown += 1;
      k.appendChild(wallCluster(c));
    });
    $("wall-k8s-block").hidden = !(h.clusters || []).length;
    $("wall-k8s-more").textContent = quiet ? "+ " + quiet + " Supervisor and vSphere namespace login" + (quiet === 1 ? "" : "s") + ", nothing wrong" : "";
    var hc = $("wall-hosts"); clear(hc);
    (h.hosts || []).forEach(function (host) { hc.appendChild(wallHost(host)); });
    // needs a look
    var need = $("wall-need"); clear(need);
    if (!n) {
      var ok = el("div", "nitem fine"); ok.appendChild(el("span", "t1", "Nothing needs a look"));
      var last = ((feed && feed.events) || []).filter(function (e) { return e.kind === "cleared"; })[0];
      if (last) ok.appendChild(el("span", "t2", "Last problem cleared at " + clock(last.time) + ": " + last.text));
      need.appendChild(ok);
    }
    h.problems.slice(0, 6).forEach(function (p) {
      var item = el("div", "nitem");
      item.appendChild(el("span", "t1", p.text));
      item.appendChild(el("span", "t2", (p.lane ? p.lane + " · " : "") + (p.known ? "open since before the page started" : p.early ? "there when the watch started, " + ago(p.since) + " ago" : "open for " + ago(p.since))));
      var t = p.trace;
      if (t) item.appendChild(el("span", "t3", {
        waiting: "Auto-trace waiting for its turn…", running: "Tracing now…",
        done: t.cause ? "Traced: " + short(t.cause, 160) : "Traced: no cause found",
        limit: "Not traced: the hourly auto-trace limit is reached", failed: "Auto-trace failed"
      }[t.state] || ""));
      else if (p.link) item.appendChild(el("span", "t3", "← " + linkText(p.link)));
      need.appendChild(item);
    });
    if (n > 6) need.appendChild(el("p", "muted", "+ " + (n - 6) + " more on the Map"));
    if (Date.now() - feedAt > 25000) {
      feedAt = Date.now();
      api("GET", "/api/changes?hours=1").then(function (d) { feed = d; drawRecent(); }).catch(function () {});
    }
    drawRecent();
  }
  // One row of the wall: the name, how it is, then what it is and its numbers.
  function wallRow(kind, name, state, cls) {
    var row = el("div", "wrow" + (cls ? " " + cls : ""));
    row.appendChild(el("span", "nm", name));
    row.appendChild(el("span", "st " + (cls ? "warn" : state.charAt(0) === "○" ? "muted" : "okc"), state));
    var words = el("span", "ln", kind);
    row.appendChild(words);
    row.say = function (text) { if (text) words.textContent += " \u00b7 " + text; };
    return row;
  }
  function wallCluster(c) {
    var ROLE_WALL = { supervisor: "Supervisor", namespace: "vSphere namespace", cluster: "Cluster", vks: "VKS cluster" };
    var state = c.problems ? "▲ " + c.problems + (c.problems === 1 ? " problem" : " problems") : c.expired ? "login expired" : c.paused ? "paused" : c.blind ? "○ can't see" : "● ok";
    var row = wallRow(ROLE_WALL[c.role] || c.kind, c.name, state, c.problems ? "hot" : c.expired || c.paused ? "stale" : "");
    var m = /(\d+) of (\d+) machines running/.exec(c.line), k = /(\d+) nodes?, (\d+) pods/.exec(c.line);
    if (m) row.say(m[1] + " of " + m[2] + " machines running");
    else if (k) row.say(k[1] + " nodes \u00b7 " + k[2] + " pods");
    var line = c.expired ? "run ./ts login on the hub" : c.paused ? "paused: VMware won't repair, scale or upgrade it" : "";
    if (!line && c.spaces && c.spaces.length) {
      line = c.spaces.filter(function (s) { return s.problems || !SYSTEM.test(s.name); }).slice(0, 4)
        .map(function (s) { return s.name + " " + s.pods + (s.problems ? " ▲" + s.problems : ""); }).join(" \u00b7 ");
    }
    if (!line && !m && !k) line = c.line.replace(/^vSphere namespace [^:]+: /, "");
    row.say(line);
    return row;
  }
  var SYSTEM = /^(kube-|vmware-system-|tkg-|tanzu-|secretgen-|kapp-|cert-manager$|ingress-nginx$)/;
  function wallHost(host) {
    var n = laneProblems(host.name), list = host.containers || [];
    var row = wallRow(host.role === "hub" ? "hub" : host.role ? "agent" : "host", host.name,
      host.error ? "▲ not answering" : n ? "▲ " + n + (n === 1 ? " problem" : " problems") : "● ok", host.error || n ? "hot" : "");
    var running = list.filter(function (c) { return c.state === "running"; }).length;
    var worst = (host.disks || []).slice().sort(function (a, b) { return b[0] - a[0]; })[0];
    row.say(host.error ? host.error : running + " of " + list.length + " running" + (worst ? " \u00b7 disk " + worst[0] + "%" : ""));
    if (list.length) {
      var sq = el("div", "wsq");
      list.forEach(function (c) { var i = el("i", c.state === "running" ? "" : c.state === "restarting" || c.state === "unhealthy" ? "u" : "x"); i.title = c.name; sq.appendChild(i); });
      row.appendChild(sq);
    }
    return row;
  }
  function drawRecent() {
    var box = $("wall-recent"); clear(box);
    var now = Date.now() / 1000;
    var rows = ((feed && feed.events) || []).filter(function (e) { return now - e.time < 3600; }).slice(0, 10);
    if (!rows.length) box.appendChild(el("div", "", feed ? "Nothing happened in the last hour." : "Loading…"));
    rows.forEach(function (e) {
      var line = el("div", e.kind === "problem" ? "warn" : e.kind === "cleared" ? "okc" : "");
      line.appendChild(el("span", "tm", clock(e.time).slice(-5)));
      line.appendChild(document.createTextNode((e.lane ? e.lane + ": " : "") + ({ problem: "▲ ", cleared: "✓ ", traced: "◆ " }[e.kind] || "") + e.text));
      box.appendChild(line);
    });
  }
  function tick() {
    var d = new Date();
    $("wall-clock").textContent = ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
  }
  setInterval(function () { if (view === "wall") tick(); }, 5000);
  $("wall-open").addEventListener("click", function () {
    show("wall");
    var v = document.documentElement;
    if (v.requestFullscreen) v.requestFullscreen().catch(function () {});   // optional: the wall works without it
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && view === "wall") show("map"); });
  document.addEventListener("mousemove", function () {
    if (view !== "wall") return;
    document.body.classList.add("peek");
    clearTimeout(peekTimer);
    peekTimer = setTimeout(function () { document.body.classList.remove("peek"); }, 3000);
  });

  // ================= Library =================
  function loadLibrary() {
    api("GET", "/api/library").then(function (d) { library = d; drawLibrary(); }).catch(failed);
  }
  function drawLibrary() {
    each("[data-kind]", function (b) {
      b.setAttribute("aria-pressed", String(b.dataset.kind === kind));
      b.textContent = "/" + b.dataset.kind + " " + library[b.dataset.kind].length;
    });
    var find = $("library-find").value.trim().toLowerCase(), list = $("library-list");
    clear(list);
    var rows = library[kind].filter(function (r) {
      return !find || find.split(/\s+/).every(function (w) { return (r.find + " " + r.title.toLowerCase()).indexOf(w) >= 0; });
    });
    if (!rows.length) list.appendChild(el("p", "muted", find ? "Nothing matches." : "Nothing here yet."));
    rows.forEach(function (r) {
      var b = el("button", "li"); b.type = "button";
      b.setAttribute("aria-pressed", String(!!openDoc && openDoc.kind === kind && openDoc.id === r.id));
      b.appendChild(el("span", "", r.title));
      b.appendChild(el("span", "sub", r.host + (r.saved ? " · saved " + r.saved : "") + (r.status ? " · " + r.status : "")));
      b.addEventListener("click", function () { openDocument(kind, r); });
      list.appendChild(b);
    });
  }
  // What is open, as lines: a heading of the document (SUMMARY, CAUSE, # a title) stands out; the rest is as written.
  function drawDoc(text) {
    var box = $("doc"), para = [], first = true;
    clear(box);
    function flush() { if (para.length) { box.appendChild(el("div", "dt", para.join("\n"))); para = []; } }
    String(text || "").split("\n").forEach(function (line) {
      var t = line.trim();
      if (first && t) {   // the name is the heading above already: the document's own "# name" line is not said twice
        first = false;
        if (/^#\s+\S/.test(t) && openDoc && t.replace(/^#\s+/, "") === openDoc.title) return;
      }
      if (/^#{1,4}\s+\S/.test(t) || /^[A-Z][A-Z ]{2,30}:?$/.test(t)) { flush(); box.appendChild(el("div", "dh", t.replace(/^#{1,4}\s+/, ""))); }
      else if (t || para.length) para.push(line);
    });
    flush();
  }
  function openDocument(k, r) {
    openDoc = { kind: k, id: r.id, title: r.title };
    $("doc-title").textContent = r.title;
    $("doc-state").className = "st-state " + (k === "cases" ? "ok" : k === "runbooks" ? "on" : "bad");
    $("doc-state").querySelector("b").textContent = { cases: "case", runbooks: "runbook", reports: "report" }[k];
    $("doc-note").textContent = k === "cases" ? "a lead written by a model and confirmed by an operator, not proof"
      : k === "runbooks" ? (r.status === "REVIEWED" ? "reviewed by a person" : "a draft written by a model: nobody has confirmed it")
      : "written by a model from a trace: check it before passing it on";
    $("doc-edit").hidden = $("doc-delete").hidden = k !== "cases";
    $("doc").textContent = "Loading...";
    drawLibrary();
    if (stacked()) $("doc-title").scrollIntoView({ block: "start" });
    api("GET", "/api/library/" + k + "?id=" + encodeURIComponent(r.id)).then(function (d) {
      openDoc.text = d.text; drawDoc(d.text);
    }).catch(function (err) { $("doc").textContent = err.message; });
  }
  function closeDocument() {
    openDoc = null;
    $("doc-title").textContent = "Select an item"; $("doc-note").textContent = ""; $("doc").textContent = "";
    $("doc-state").className = "st-state"; $("doc-state").querySelector("b").textContent = "nothing open";
    $("doc-edit").hidden = $("doc-delete").hidden = true;
  }
  each("[data-kind]", function (b) {
    b.addEventListener("click", function () { kind = b.dataset.kind; if (library) drawLibrary(); });
  });
  $("library-find").addEventListener("input", function () { if (library) drawLibrary(); });
  $("doc-delete").addEventListener("click", function () {
    if (!openDoc) return;
    dialog({ title: "Delete this case for every host?",
      text: openDoc.title + "\n\nIt will not come back. Other hosts stop seeing it after ./ts next runs on this host.",
      buttons: [{ label: "Delete it", cls: "danger", value: true }, { label: "Keep it", value: false }] })
      .then(function (yes) {
        if (yes) api("POST", "/api/library/delete", { id: openDoc.id }).then(function () { closeDocument(); loadLibrary(); }).catch(failed);
      });
  });
  $("doc-edit").addEventListener("click", function () {
    if (!openDoc || openDoc.text === undefined) return;
    dialog({ title: "Edit this case", text: "Other hosts see the change after ./ts next runs on this host.", input: openDoc.text,
      buttons: [{ label: "Save changes", cls: "primary", value: "input" }, { label: "Cancel", value: null }] })
      .then(function (text) {
        if (text === null) return;
        var id = openDoc.id, title = openDoc.title;
        api("POST", "/api/library/save", { id: id, text: text }).then(function () {
          loadLibrary(); openDocument("cases", { id: id, title: title });
        }).catch(failed);
      });
  });

  start();
})();
'''
