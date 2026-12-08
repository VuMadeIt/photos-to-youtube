const $ = (id) => document.getElementById(id);
let status = null;
let videos = [];
let filter = "all";
let lastVideoFetch = 0;
let builtKeys = "";
let lastCounts = "";

const STATE_LABEL = {
  pending: "Waiting", uploading: "Uploading", uploaded: "Processing", verified: "On YouTube",
  deleted: "Removed", failed: "Failed", rejected: "Refused", restricted: "Blocked",
};
const PROBLEMS = new Set(["failed", "rejected", "restricted"]);

function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 4000);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.body || opts.post ? "POST" : "GET",
    headers: { "X-P2Y": "1", ...(opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}) },
    body: opts.body instanceof FormData ? opts.body : opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "Something went wrong.");
  return data;
}

const gb = (b) => (b >= 1e9 ? (b / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(b / 1e6)) + " MB");
const fmtDur = (s) => (s == null ? "" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

function renderStatus(s) {
  const { setup, scan, counts, pipeline, photos } = s;

  // step 1
  $("secret-box").hidden = setup.client_secret;
  $("connect-box").hidden = !setup.client_secret || setup.connected;
  $("connect-btn").disabled = setup.connecting;
  $("connect-btn").textContent = setup.connecting ? "Waiting for Google…" : "Sign in with Google";
  $("connected-box").hidden = !setup.connected;
  $("connected-box").textContent = setup.demo ? "Demo mode: nothing is really uploaded or deleted." : setup.channel ? `Uploading to ${setup.channel.title}.` : "Connected.";
  $("step-youtube").classList.toggle("done", setup.connected);
  $("step-youtube").querySelector(".tick").hidden = !setup.connected;
  if (setup.channel) {
    const c = $("channel");
    c.hidden = false;
    c.innerHTML = `${setup.channel.thumbnail ? `<img src="${setup.channel.thumbnail}" alt="">` : ""}<span></span>`;
    c.querySelector("span").textContent = setup.channel.title;
  }

  // step 2
  if (setup.takeout_root && !$("folder").value && document.activeElement !== $("folder")) $("folder").value = setup.takeout_root;
  $("scan-btn").disabled = scan.running;
  $("scan-btn").textContent = counts.total ? "Scan again" : "Scan folder";
  let msg = scan.message || "";
  if (!scan.running && scan.error) msg = scan.error;
  else if (!scan.running && counts.total) msg = `${counts.total} videos, ${gb(counts.total_bytes)}.` + (scan.stats ? ` Skipped ${scan.stats.motion_photos} motion-photo clips.` : "");
  $("scan-msg").textContent = msg;
  $("step-takeout").classList.toggle("done", counts.total > 0);
  $("step-takeout").querySelector(".tick").hidden = !counts.total;

  // step 3
  if (document.activeElement !== $("auto-delete")) $("auto-delete").checked = setup.auto_delete;
  const busy = pipeline.running || pipeline.phase === "signin" || photos.busy === "delete" || !!photos.retry_at;
  $("start-btn").disabled = busy || !setup.connected || !counts.total;
  $("start-btn").textContent = pipeline.running ? "Working…" : counts.deleted || counts.uploaded || counts.verified ? "Continue" : "Start";
  $("stop-btn").hidden = !busy;

  // progress
  $("progress").hidden = !counts.total;
  const onYT = counts.uploaded + counts.verified + counts.deleted + counts.restricted;
  const bad = counts.failed + counts.rejected + counts.restricted;
  $("s-total").textContent = counts.total;
  $("s-size").textContent = gb(counts.total_bytes);
  $("s-up").textContent = onYT;
  $("s-ok").textContent = counts.verified + counts.deleted;
  $("s-del").textContent = counts.deleted;
  $("s-freed").textContent = counts.freed_bytes ? `${gb(counts.freed_bytes)} freed` : "space freed";
  $("s-bad").textContent = bad;
  $("bar-up").style.width = counts.total ? (onYT / counts.total) * 100 + "%" : 0;
  $("bar-del").style.width = counts.total ? (counts.deleted / counts.total) * 100 + "%" : 0;

  const cur = pipeline.current;
  $("current").hidden = !cur;
  if (cur) {
    const pct = cur.size ? Math.min(100, (cur.sent / cur.size) * 100) : 0;
    $("cur-name").textContent = `Uploading ${cur.filename} → "${cur.title}"`;
    $("cur-pct").textContent = `${gb(cur.sent)} of ${gb(cur.size)}`;
    $("cur-bar").style.width = pct + "%";
  }

  const banner = $("banner");
  if (pipeline.paused_until && pipeline.paused_until * 1000 > Date.now()) {
    const when = new Date(pipeline.paused_until * 1000);
    banner.hidden = false;
    banner.textContent = `YouTube's daily limit is used up. Leave this window open and it carries on by itself at ${when.toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })}.`;
  } else if (photos.busy && !photos.signed_in && photos.browser) {
    banner.hidden = false;
    banner.textContent = "Sign in to Google Photos in the Chrome window that just opened. Removing videos starts once you're in.";
  } else banner.hidden = true;

  const problems = (counts.failed || 0) + (counts.restricted || 0) + (counts.rejected || 0);
  const phases = {
    uploading: "Uploading.", organizing: "Adding videos to playlists.", processing: "Waiting for YouTube to finish processing the last uploads.",
    waiting: "Waiting.", signin: "Google signed the app out of YouTube. Click Sign in with Google above and it carries on by itself.", paused: "Paused until YouTube's limit resets.", done: problems ? `Finished. ${problems} video${problems === 1 ? " needs" : "s need"} a look under Problems.` : "All videos are on YouTube.", stopped: "Stopped.", idle: "",
  };
  let phase = phases[pipeline.phase] ?? "";
  if (photos.current) phase += ` Removing ${photos.current} from Photos.`;
  $("phase").textContent = phase.trim();

  // log
  const log = $("log");
  log.innerHTML = "";
  for (const e of s.log) {
    const li = document.createElement("li");
    li.className = e.level;
    const t = document.createElement("time");
    t.textContent = new Date(e.t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    const span = document.createElement("span");
    span.textContent = e.text;
    li.append(t, span);
    log.prepend(li);
  }
}

function matches(v) {
  if (filter === "keep") return v.keep;
  if (filter === "done") return v.state === "deleted" || v.state === "verified";
  if (filter === "problem") return PROBLEMS.has(v.state);
  if (filter === "todo") return !["deleted", "verified"].includes(v.state);
  return true;
}

const io = new IntersectionObserver((entries) => {
  for (const e of entries) {
    if (!e.isIntersecting) continue;
    const box = e.target;
    io.unobserve(box);
    if (box.dataset.state === "deleted" && !box.dataset.force) continue;
    const vid = document.createElement("video");
    vid.muted = true;
    vid.preload = "metadata";
    vid.playsInline = true;
    vid.src = `/media/${box.dataset.key}#t=0.8`;
    vid.onerror = () => { vid.remove(); box.querySelector(".ph").hidden = false; };
    vid.onloadeddata = () => (box.querySelector(".ph").hidden = true);
    box.addEventListener("mouseenter", () => vid.play().catch(() => {}));
    box.addEventListener("mouseleave", () => { vid.pause(); });
    box.prepend(vid);
  }
}, { rootMargin: "300px" });

function card(v) {
  const el = document.createElement("article");
  el.className = "card";
  el.dataset.key = v.key;
  el.innerHTML = `
    <div class="thumb" data-key="${v.key}"><span class="ph">No preview</span><span class="badge"></span><span class="dur"></span></div>
    <div class="meta">
      <span class="when"></span><span class="where"></span><span class="yt"></span><span class="err"></span>
      <label class="keep-toggle"><input type="checkbox"> Keep in Photos</label>
    </div>`;
  el.querySelector("input").addEventListener("change", async (e) => {
    v.keep = e.target.checked ? 1 : 0;
    patch(el, v);
    try { await api("/api/keep", { body: { keys: [v.key], keep: !!v.keep } }); } catch (err) { toast(err.message); }
  });
  const dt = v.taken_at ? new Date(v.taken_at * 1000) : null;
  el.querySelector(".when").textContent = dt ? dt.toLocaleString([], { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" }) : v.filename;
  el.querySelector(".where").textContent = v.place || v.filename;
  el.querySelector(".where").title = v.filename;
  el.querySelector(".dur").textContent = fmtDur(v.duration);
  io.observe(el.querySelector(".thumb"));
  patch(el, v);
  return el;
}

function patch(el, v) {
  el.classList.toggle("keep", !!v.keep);
  el.classList.toggle("deleted", v.state === "deleted");
  el.hidden = !matches(v);
  el.querySelector(".thumb").dataset.state = v.state;
  const badge = el.querySelector(".badge");
  badge.className = `badge ${v.state}`;
  badge.textContent = STATE_LABEL[v.state] || v.state;
  badge.hidden = v.state === "pending";
  el.querySelector("input").checked = !!v.keep;
  el.querySelector("input").disabled = v.state === "deleted";
  const yt = el.querySelector(".yt");
  yt.innerHTML = v.youtube_id ? `<a href="https://youtu.be/${v.youtube_id}" target="_blank" rel="noopener">Watch on YouTube</a>` : "";
  el.querySelector(".err").textContent = PROBLEMS.has(v.state) || v.error ? v.error || "" : "";
}

function renderLibrary() {
  $("library").hidden = !videos.length;
  const keys = videos.map((v) => v.key).join();
  const groups = $("groups");
  if (keys !== builtKeys) {
    builtKeys = keys;
    groups.innerHTML = "";
    const byMonth = new Map();
    for (const v of videos) {
      const d = v.taken_at ? new Date(v.taken_at * 1000) : null;
      const k = d ? `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}` : "unknown";
      if (!byMonth.has(k)) byMonth.set(k, []);
      byMonth.get(k).push(v);
    }
    for (const [k, list] of byMonth) {
      const g = document.createElement("div");
      g.className = "group";
      g.dataset.month = k;
      const [y, m] = k.split("-");
      g.innerHTML = `<h3><b>${k === "unknown" ? "No date" : `${MONTHS[+m - 1]} ${y}`}</b><span></span></h3><div class="grid"></div>`;
      g.querySelector("span").textContent = `${list.length} video${list.length === 1 ? "" : "s"}`;
      const grid = g.querySelector(".grid");
      for (const v of list) grid.append(card(v));
      groups.append(g);
    }
  } else {
    const byKey = new Map(videos.map((v) => [v.key, v]));
    for (const el of groups.querySelectorAll(".card")) patch(el, byKey.get(el.dataset.key));
  }
  for (const g of groups.querySelectorAll(".group")) g.hidden = !g.querySelector(".card:not([hidden])");
  const counts = { all: videos.length, keep: 0, todo: 0, done: 0, problem: 0 };
  const saved = filter;
  for (const f of ["keep", "todo", "done", "problem"]) { filter = f; counts[f] = videos.filter(matches).length; }
  filter = saved;
  for (const b of $("filters").querySelectorAll("button")) {
    const label = b.textContent.replace(/\s*\d+$/, "");
    b.innerHTML = `${label}<span class="n">${counts[b.dataset.f]}</span>`;
  }
}

async function refreshVideos() {
  videos = await api("/api/videos");
  lastVideoFetch = Date.now();
  renderLibrary();
}

async function tick() {
  try {
    status = await api("/api/status");
    renderStatus(status);
    const active = status.pipeline.running || status.photos.busy || status.scan.running;
    // Refetch right away when totals move, so cards don't lag the counters.
    const countsKey = JSON.stringify(status.counts);
    if (countsKey !== lastCounts || Date.now() - lastVideoFetch > (active ? 4000 : 30000)) {
      lastCounts = countsKey;
      await refreshVideos();
    }
  } catch (e) {
    $("phase").textContent = "Can't reach the app. Is the black window still open?";
  }
  setTimeout(tick, 1500);
}

$("secret-input").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  try { await api("/api/client-secret", { body: fd }); toast("Key file saved."); } catch (err) { toast(err.message); }
  e.target.value = "";
});
$("connect-btn").onclick = () => api("/api/connect", { post: true }).catch((e) => toast(e.message));
$("browse-btn").onclick = async () => {
  try { const r = await api("/api/pick-folder", { post: true }); if (r.path) $("folder").value = r.path; } catch (e) { toast(e.message); }
};
$("scan-btn").onclick = async () => {
  const path = $("folder").value.trim();
  if (!path) return toast("Pick your Takeout folder first.");
  try { await api("/api/scan", { body: { path } }); builtKeys = ""; } catch (e) { toast(e.message); }
};
$("auto-delete").onchange = (e) => api("/api/settings", { body: { auto_delete: e.target.checked } });
$("start-btn").onclick = () => api("/api/start", { post: true }).catch((e) => toast(e.message));
$("stop-btn").onclick = () => api("/api/stop", { post: true });
$("open-photos").onclick = () => api("/api/photos/open", { post: true }).catch((e) => toast(e.message));
$("retry-btn").onclick = () => api("/api/retry", { post: true }).then(() => toast("Failed uploads will be tried again on Start.")).catch((e) => toast(e.message));
$("trash-btn").onclick = () => {
  if (confirm("Empty the Google Photos trash now? Everything in it is deleted for good, including things you trashed yourself.")) {
    api("/api/photos/empty_trash", { post: true }).catch((e) => toast(e.message));
  }
};
$("keep-none").onclick = async () => {
  const keys = videos.filter((v) => v.keep).map((v) => v.key);
  if (!keys.length) return;
  await api("/api/keep", { body: { keys, keep: false } });
  refreshVideos();
};
$("filters").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  filter = b.dataset.f;
  for (const x of $("filters").querySelectorAll("button")) x.classList.toggle("on", x === b);
  renderLibrary();
});

tick();
