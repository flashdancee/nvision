"use strict";
const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const show = (id, yes) => { $(id).hidden = !yes; };
const el = (tag, value, cls) => {
  const node = document.createElement(tag);
  node.textContent = value;
  if (cls) node.className = cls;
  return node;
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}
let key = "", site, camera, snapshot, generation = 0, listing = 0, playing = 0;
let pages = [null], next, rows = [], selected, blob, action;
const labels = {clock: "Clock ahead", waiting: "No clip yet", archive: "Archive only",
                stale: "Stale clip", paired: "Paired", pending: "Awaiting claim"};
const label = state => labels[state] || state[0].toUpperCase() + state.slice(1);
const badge = state => el("span", label(state), "badge " + state);
const clock = ms => new Date(ms).toLocaleTimeString([], {hour12:false});
const day = ms => new Date(ms).toLocaleDateString([], {month:"short",day:"numeric",year:"numeric"});
const timestamp = ms => day(ms) + " · " + clock(ms);
const end = row => row.start_ms + row.duration_ms;
function age(ms) {
  if (ms == null) return "—";
  const seconds = Math.round((snapshot.now_ms - ms) / 1000);
  if (seconds < -5) return "Clock ahead";
  if (seconds < 5) return "Just now";
  if (seconds < 60) return seconds + "s ago";
  if (seconds < 3600) return Math.floor(seconds/60) + "m ago";
  if (seconds < 86400) return Math.floor(seconds/3600) + "h ago";
  return day(ms);
}
function bytes(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n/1024).toFixed(1) + " KiB";
  return (n/1048576).toFixed(1) + " MiB";
}
function notice(message) {
  text("notice", message);
  show("notice", !!message);
}
async function request(url, body, video=false) {
  const headers = {Authorization:"Bearer " + key};
  const options = {headers, method:body ? "POST" : "GET", redirect:"error"};
  if (body) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  if (!response.ok) {
    if (response.status === 401) throw new Error("The operator key was rejected.");
    throw new Error((await response.json()).error || "Request failed");
  }
  return video ? response.blob() : response.json();
}
function resetPlayer(message) {
  playing++;
  selected = null;
  const video = $("video");
  video.pause();
  video.removeAttribute("src");
  video.load();
  if (blob) URL.revokeObjectURL(blob);
  blob = null;
  show("video", false);
  show("poster", true);
  text("prompt", message);
  text("caption", "");
}
function resetArchive() {
  listing++;
  rows = [];
  pages = [null];
  $("until").value = "";
  next = null;
  resetPlayer("Choose a clip to review");
  renderClips();
}
let view = "wall", equal = false, followFirstCamera = true;
const tiles = new Map();
const displayName = id => id[0].toUpperCase() + id.slice(1).replace(/_/g," ");
function captureTime(ms) {
  const date = new Date(ms);
  const pad = n => String(n).padStart(2, "0");
  return date.getFullYear()+"-"+pad(date.getMonth()+1)+"-"+pad(date.getDate())+" "+clock(ms);
}

function removeTile(tile) {
  tile.remove();
  if (tile.url) URL.revokeObjectURL(tile.url);
}

function clearWall() {
  for (const tile of tiles.values()) removeTile(tile);
  tiles.clear();
}

async function preview(tile, c) {
  if (tile.pending || !c.latest_id || tile.clip === c.latest_id) return;
  tile.pending = true;
  try {
    const frame = await request(base()+"/"+c.latest_id+"/preview.jpg",null,true);
    if (!tile.isConnected) return;
    const img = tile.querySelector("img");
    if (tile.url) URL.revokeObjectURL(tile.url);
    tile.url = URL.createObjectURL(frame);
    img.src = tile.url;
    tile.clip = c.latest_id;
    tile.querySelector(".stamp").textContent = captureTime(c.latest_start_ms);
    tile.querySelector(".message").replaceChildren();
  } catch {
    tile.querySelector(".message").textContent = "Preview unavailable";
  } finally { tile.pending = false; }
}

function wall() {
  const node = $("wall");
  const cameras = site.cameras;
  node.dataset.count = cameras.length;
  node.classList.toggle("priority", !equal);
  for (const [id,tile] of tiles) {
    if (cameras.some(c => c.id === id)) continue;
    removeTile(tile);
    tiles.delete(id);
  }
  const order = equal ? cameras : [camera,...cameras.filter(c => c !== camera)];
  order.forEach((c,i) => {
    let tile = tiles.get(c.id);
    if (!tile) {
      tile = el("button","","feed");
      const img = new Image();
      img.alt = "";
      const legend = el("span",displayName(c.id),"legend");
      legend.append(el("span","","problem"));
      tile.append(img,el("span","","message"),el("span","","stamp"),legend,el("span","","open"));
      tiles.set(c.id,tile);
      tile.onclick = () => {
        if (camera.id === c.id) openArchive(c.id,true);
        else {
          chooseCamera(c.id);
          wall();
          tile.focus({preventScroll:true});
        }
      };
    }
    if (node.children[i] !== tile) node.insertBefore(tile,node.children[i] || null);
    tile.setAttribute("aria-pressed", c === camera);
    tile.querySelector(".open").textContent = c === camera ? "Review clips" : "Select camera";
    tile.title = displayName(c.id) + " · " + label(c.state) +
      (c.latest_id ? " · Latest saved frame" : "") + (c === camera ? " · Review clips" : " · Select camera");
    tile.querySelector(".problem").textContent = c.state === "recording" ? "" : label(c.state);
    if (!tile.clip && !tile.pending)
      tile.querySelector(".message").replaceChildren(icon("camera"),c.latest_id ? "Loading…" : "No saved clips");
    preview(tile,c);
  });
}

function chooseCamera(id) {
  const next = site.cameras.find(c => c.id === id);
  if (!next) return;
  followFirstCamera = false;
  if (next.id !== camera.id) resetArchive();
  camera = next;
  $("source").value = id;
  updateCount();
}

function updateCount() {
  text("clipCount", camera.clips + (camera.clips === 1 ? " clip" : " clips"));
  $("saveBtn").disabled = !selected && !camera.latest_id;
}

function navigate(target) {
  view = camera ? target : "manage";
  for (const name of ["wall","archive","manage"]) {
    show(name,view === name);
    $(name+"Btn").setAttribute("aria-pressed",view === name);
  }
  document.querySelector("main").scrollTop = 0;
  if (view !== "archive") {
    listing++;
    if (selected) resetPlayer("Choose a clip to review");
    if (camera) updateCount();
  }
  if (view === "wall") wall();
  if (view === "archive") draw();
}

async function openArchive(id, autoplay=false) {
  chooseCamera(id);
  navigate("archive");
  if (autoplay) resetArchive();
  if (!rows.length || pages.at(-1) === null) await list();
  if (autoplay && camera?.id === id && view === "archive" && rows.length && !selected) play(rows[0]);
}

function siteButton(s) {
  const button = el("button","");
  button.title = s.name + " · " + label(s.state) + " · " + s.site_id;
  button.setAttribute("aria-pressed", s === site);
  button.append(icon("building"), el("span",s.name), el("i","","dot " + s.state));
  button.onclick = async () => {
    if ($("picker").open) $("picker").close();
    await reload(s.site_id,null);
    if (site?.site_id === s.site_id) navigate(camera ? "wall" : "manage");
  };
  return button;
}

async function refresh(siteId = site?.site_id, cameraId) {
  const run = ++generation;
  const data = await request("/api/sites");
  if (run !== generation) return;
  const oldSite = site, oldCamera = camera;
  snapshot = data;
  site = data.sites.find(s => s.site_id === siteId) || data.sites[0];
  const switched = oldSite?.site_id !== site?.site_id;
  if (switched) {
    clearWall();
    followFirstCamera = true;
  }
  camera = (!followFirstCamera && site?.cameras.find(c => c.id === (cameraId ?? camera?.id))) || site?.cameras[0];
  const changed = switched || oldCamera?.id !== camera?.id;
  if (changed) resetArchive();
  show("login",false);
  show("shell",true);
  text("sync","Updated " + clock(data.now_ms));
  $("usage").max = data.quota_bytes;
  $("usage").value = data.used_bytes;
  text("capacity",bytes(data.used_bytes) + " of " + bytes(data.quota_bytes));
  notice(data.used_bytes >= data.quota_bytes * .9 ?
    "Archive near capacity. New clips that exceed the quota will stay queued on Connect." : "");
  text("count",data.sites.length);
  $("sites").replaceChildren(...data.sites.map(siteButton));
  show("detail",site);
  show("empty",!site);
  text("siteName",site?.name || "Sites");
  $("statusDot").className = "dot " + (site?.state || "");
  $("siteBtn").title = site ? label(site.state)+" · Switch site" : "Manage sites";
  for (const name of ["wall","layout","archive","search","save"]) $(name+"Btn").disabled = !camera;
  for (const name of ["healthBtn","queueBtn","dropped"]) show(name,camera);
  if (!camera) navigate("manage");
  if (!site) return;
  text("name",site.name);
  $("state").replaceChildren(badge(site.state));
  text("heartbeat",site.heartbeat_ms ? "Heartbeat " + age(site.heartbeat_ms) : "No heartbeat");
  text("copySite","ID " + site.site_id.slice(0,8));
  $("copySite").title = "Copy site ID · " + site.site_id;
  $("revoke").disabled = site.state === "revoked";
  text("cameraCount",site.cameras.length);
  const active = site.cameras.filter(c => c.state === "recording").length;
  const sum = field => site.cameras.reduce((total,c) => total + c[field],0);
  text("recording", active + " recording");
  text("queued",site.cameras.some(c=>c.reported_state) ? sum("queued_clips") + " queued" : "Queue unknown");
  text("dropped",sum("dropped_clips") ? sum("dropped_clips")+" dropped" : "");
  text("summary", camera ? active + " recording" : "");
  show("noCameras", !camera);
  text("noCameras", ({
    pending:"Enter the site’s one-time code in Connect to pair it.",
    expired:"The claim expired. Issue a new code to pair Connect.",
    revoked:"Access revoked. Issue a new code to reconnect.",
    paired:"Paired. Waiting for the first heartbeat from Connect."
  })[site.state] || "No cameras reported yet.");
  $("cameras").replaceChildren(...site.cameras.map(cameraRow));
  if (!camera) { clearWall(); return; }
  if ($("source").options.length !== site.cameras.length ||
      site.cameras.some((c,i) => $("source").options[i].value !== c.id)) {
    $("source").replaceChildren(...site.cameras.map(c => new Option(displayName(c.id),c.id)));
  }
  $("source").value = camera.id;
  updateCount();
  if (!oldCamera || switched) navigate("wall");
  else if (view === "wall") wall();
  else if (view === "archive" && (changed || (pages.at(-1) == null &&
           (!rows.length || oldCamera?.clips !== camera.clips)))) await list();
}

$("wallBtn").onclick = () => navigate("wall");
$("layoutBtn").onclick = () => {
  equal = !equal;
  $("layoutBtn").setAttribute("aria-pressed",equal);
  navigate("wall");
};
$("archiveBtn").onclick = () => openArchive(camera.id);
$("searchBtn").onclick = () => { openArchive(camera.id); $("until").focus(); };
$("source").onchange = () => openArchive($("source").value);
$("manageBtn").onclick = $("healthBtn").onclick = $("queueBtn").onclick = () => navigate("manage");
$("siteBtn").onclick = () => {
  $("choices").replaceChildren(...snapshot.sites.map(siteButton));
  $("picker").showModal();
};
$("closePicker").onclick = () => $("picker").close();
$("editSites").onclick = () => { $("picker").close(); navigate("manage"); };
$("saveBtn").onclick = async () => {
  const clip = selected || camera.latest_id;
  const name = camera.id;
  const run = playing;
  try {
    const data = await request(base()+"/"+clip,null,true);
    if (run !== playing) return;
    const link = el("a","");
    link.download = name + "-" + clip + ".mp4";
    link.href = URL.createObjectURL(data);
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),30000);
  } catch (e) { notice("Could not download this clip. " + e.message); }
};
async function reload(...args) {
  try { await refresh(...args); }
  catch (e) {
    text("sync","Refresh failed");
    notice("Status may be outdated. " + e.message);
  }
}
function cameraRow(c) {
  const button = el("button","","columns cam");
  button.setAttribute("aria-pressed", c === camera);
  const name = el("strong",c.id,"row");
  name.prepend(icon("camera"));
  const state = badge(c.state);
  if (c.state === "waiting" && c.clips) state.textContent = "Awaiting clip";
  button.append(name, state);
  function cell(title, value, warn=false) {
    const node = el("span",value,warn ? "bad" : "");
    node.dataset.label = title;
    button.append(node);
    return node;
  }
  const capture = cell("Last capture",age(c.last_capture_ms));
  if (c.last_capture_ms != null) capture.title = timestamp(c.last_capture_ms);
  if (c.reported_state && c.reported_state !== c.state)
    capture.append(el("em","Reported " + c.reported_state));
  const saved = cell("Last saved",age(c.last_clip_ms));
  if (c.last_clip_ms != null) saved.title = timestamp(c.last_clip_ms);
  const queue = cell("Queued",c.reported_state ? c.queued_clips : "—");
  if (c.queued_clips) queue.append(el("em",bytes(c.queued_bytes)));
  cell("Dropped",c.reported_state ? c.dropped_clips : "—",c.dropped_clips > 0);
  button.onclick = () => openArchive(c.id,true);
  return button;
}
const base = () => "/api/sites/" + site.site_id + "/segments";
async function list(target=pages) {
  const run = ++listing;
  const before = target.at(-1);
  try {
    const result = await request(base() + "?camera=" + camera.id + (before != null ? "&before=" + before : ""));
    if (run !== listing) return;
    if (target !== pages) resetPlayer("Choose a clip to review");
    pages = target;
    if (pages[0] == null) $("until").value = "";
    rows = result.segments;
    next = result.before;
    renderClips();
  } catch (e) {
    if (run === listing) notice("Could not load saved clips. " + e.message);
  }
}
function renderClips() {
  const list = $("clips");
  list.replaceChildren();
  show("latest",pages.at(-1) != null);
  if (!rows.length) {
    list.append(el("p",pages[0] == null ? "No clips saved yet" : "No clips through this minute","empty"));
    text("prompt",pages[0] == null ? "Waiting for a saved clip" : "Try a later time");
  } else if (!selected) text("prompt","Choose a clip to review");
  rows.forEach((r,i) => {
    const gap = i && rows[i-1].start_ms - end(r);
    if (gap > 0) list.append(el("div", "Gap · " + (gap/1000).toLocaleString() + " s", "gap"));
    const button = el("button","");
    button.setAttribute("aria-pressed",r.id === selected);
    button.dataset.id = r.id;
    button.title = timestamp(r.start_ms);
    const when = el("span",clock(r.start_ms),"clipTime");
    when.append(el("span",day(r.start_ms)));
    const length = el("span",r.duration_ms/1000 + " s");
    length.append(el("span",bytes(r.bytes)));
    button.append(icon("film"),when,length);
    button.onclick = () => play(r);
    list.append(button);
  });
  show("pages", next != null || pages.length > 1);
  $("newer").disabled = pages.length < 2;
  $("older").disabled = next == null;
  show("timeline",rows.length);
  draw();
}
async function play(row) {
  resetPlayer("Loading clip…");
  const run = playing;
  selected = row.id;
  for (const button of $("clips").querySelectorAll("button"))
    button.setAttribute("aria-pressed",+button.dataset.id === selected);
  draw();
  async function load(compat) {
    const data = await request(base()+"/"+row.id+(compat ? "/compat.mp4" : ""),null,true);
    if (run !== playing) return;
    const video = $("video");
    if (blob) URL.revokeObjectURL(blob);
    blob = URL.createObjectURL(data);
    video.src = blob;
    text("caption",displayName(camera.id) + "  /  " + timestamp(row.start_ms) + "  ·  " + row.duration_ms/1000 + " s" + (compat ? "  ·  H.264 preview" : ""));
    show("poster",false);
    show("video",true);
    try { await video.play(); }
    catch (error) {
      if (run !== playing || error.name === "NotAllowedError" || error.name === "AbortError") return;
      if (compat) throw error;
      show("video",false);
      show("poster",true);
      text("prompt","Preparing H.264 playback…");
      await load(true);
    }
  }
  try { await load(false); }
  catch {
    if (run === playing) resetPlayer("Playback unavailable. Download the original clip or retry.");
  }
}
function bounds() {
  return [rows.at(-1).start_ms, Math.max(...rows.map(end))];
}
function draw() {
  if (!rows.length) return;
  const track = $("track");
  const [a,b] = bounds();
  track.width = track.clientWidth * devicePixelRatio;
  const ctx = track.getContext("2d");
  const scale = track.width/(b-a);
  for (const row of rows) {
    ctx.fillStyle = row.id === selected ? "#ffb577" : "#e56205";
    ctx.fillRect((row.start_ms-a)*scale,3,Math.max(1,row.duration_ms*scale-1),20);
  }
  $("ticks").replaceChildren(el("span",clock(a)),el("span",clock(b)));
}
$("track").onclick = event => {
  const [a,b] = bounds();
  const t = a + (b-a)*event.offsetX/$("track").clientWidth;
  const row = rows.find(r => r.start_ms <= t && end(r) >= t);
  if (row) play(row);
};
window.addEventListener("resize",draw);
$("older").onclick = () => list([...pages,next]);
$("newer").onclick = () => list(pages.slice(0,-1));
$("search").onsubmit = event => {
  event.preventDefault();
  list([Math.max(0,new Date($("until").value).getTime()+60000)]);
};
$("latest").onclick = () => list([null]);
$("reload").onclick = () => reload();
$("logout").onclick = () => {
  key = "";
  generation++;
  resetArchive();
  clearWall();
  snapshot = site = camera = null;
  show("shell",false);
  show("login",true);
  location.reload();
};
$("copySite").onclick = async () => {
  try { await navigator.clipboard.writeText(site.site_id); text("copySite","Copied"); }
  catch { text("copySite",site.site_id); }
};
$("loginForm").onsubmit = async event => {
  event.preventDefault();
  key = $("key").value.trim();
  $("key").value = "";
  try { await refresh(); }
  catch (e) { key = ""; text("loginError",e.message); $("key").focus(); }
};
function openAction(kind) {
  action = kind;
  const create = kind === "create", revoke = kind === "revoke";
  text("actionTitle",create ? "Create site" : revoke ? "Revoke access?" : "Issue a new code?");
  text("actionText", create ? "Create a one-time claim code for nvision Connect." :
    (revoke ? "Revoke the connector and any unused code for " : "Immediately disconnect the current connector and replace any code for ") +
    site.name + "? Saved clips will remain available.");
  show("newName",create);
  show("nameLabel",create);
  $("newName").required = create;
  $("newName").value = "";
  show("code",false);
  text("actionError","");
  text("cancel","Cancel");
  text("confirm",create ? "Create site" : revoke ? "Revoke access" : "Issue code");
  $("confirm").classList.toggle("danger",revoke);
  $("modal").showModal();
}
$("add").onclick = $("first").onclick = () => openAction("create");
$("pair").onclick = () => openAction("pair");
$("revoke").onclick = () => openAction("revoke");
$("cancel").onclick = () => $("modal").close();
$("modal").onclose = () => { $("code").value = ""; };
$("actionForm").onsubmit = async event => {
  event.preventDefault();
  $("confirm").disabled = true;
  try {
    if (action === "copy") {
      $("code").select();
      await navigator.clipboard.writeText($("code").value);
      text("confirm","Copied");
      return;
    }
    const create = action === "create";
    const url = create ? "/api/sites" : "/api/sites/" + site.site_id + "/" + action;
    const result = await request(url,create ? {name:$("newName").value} : {});
    if (result.code && $("modal").open) {
      action = "copy";
      text("actionTitle","Pair " + result.name);
      text("actionText","Enter this code in Connect before " + clock(result.expires_ms) +
        ". It works once and cannot be viewed again after closing.");
      show("newName",false);
      show("nameLabel",false);
      show("code",true);
      $("code").value = result.code;
      text("cancel","Done");
      text("confirm","Copy code");
      text("actionError","");
    } else $("modal").close();
    await reload(result.site_id || site.site_id);
  } catch (e) {
    text("actionError",action === "copy" ? "Select and copy the code manually." : e.message);
  } finally { $("confirm").disabled = false; }
};
setInterval(() => { if (key && snapshot && !document.hidden) reload(); },5000);
