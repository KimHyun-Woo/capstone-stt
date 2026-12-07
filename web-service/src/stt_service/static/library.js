import { $, api, badge, duration, json, poll, timestamp } from "./common.js";
import { enableReorder } from "./library-sort.js";

const endpoint = "/v1/library";
const systemFolders = {all:"모든 폴더", unfiled:"미분류"};
let menu, listing, saving = false, generation = 0;
const selected = new Set();

function item(tag, text, classes) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (classes) el.className = classes;
  return el;
}
function linkFor(folder) {
  return "/library?" + new URLSearchParams({folder});
}
function grip(label) {
  const b = item("button","⠿","grip");
  b.type = "button"; b.setAttribute("aria-label", label + " 순서 조정"); b.title = "드래그 또는 위·아래 방향키로 이동";
  return b;
}
function notice(message) {
  $("library-message").textContent = message;
}
function displayMenu(data, active) {
  menu = data;
  const root = $("library-folders"), nodes = [];
  for (const f of data.folders) {
    const row = item("div",null,"library-folder"), a = item("a", f.name);
    row.dataset.id = f.id; a.href = linkFor(f.id); a.draggable = false; a.title = f.name;
    if (active === f.id) a.setAttribute("aria-current","page");
    row.append(grip(f.name), a); nodes.push(row);
  }
  root.replaceChildren(...nodes);
  for (const a of document.querySelectorAll("[data-system-folder]")) {
    if (a.dataset.systemFolder === active) a.setAttribute("aria-current","page");
    else a.removeAttribute("aria-current");
  }
}
function paramsForPage() {
  const params = new URLSearchParams(location.search), result = new URLSearchParams();
  for (const name of ["folder","q","status","page"]) if (params.get(name)) result.set(name, params.get(name));
  return result;
}
function updateSelection() {
  const count = selected.size, n = listing?.items.length || 0;
  $("library-selected").textContent = count ? count + "개 선택" : "";
  $("move-jobs").disabled = !count || saving;
  $("library-all").disabled = !n;
  $("library-all").checked = !!n && count === n;
  $("library-all").indeterminate = count > 0 && count < n;
}
function jobRow(job) {
  const row = item("li",null,"library-row");
  row.dataset.id = job.job_id;
  const check = item("input"); check.type = "checkbox"; check.setAttribute("aria-label", job.original_filename + " 선택");
  check.onchange = () => {
    if (check.checked) selected.add(job.job_id); else selected.delete(job.job_id);
    updateSelection();
  };
  const details = item("div",null,"library-file"), anchor = item("a",job.original_filename);
  const params = paramsForPage();
  params.set("from","library");
  anchor.href = "/jobs/" + job.job_id + "?" + params;
  anchor.draggable = false;
  anchor.onclick = () => history.replaceState({libraryFocus:job.job_id},"",location.href);
  const sub = item("span",timestamp(job.created_at) + (job.duration_ms == null ? "" : " · " + duration(job.duration_ms)), "small muted");
  details.append(anchor, sub);
  const state = item("span"); badge(state, {status:"completed", outcome:job.outcome});
  const folder = menu.folders.find(f => f.id === job.folder);
  const folderName = item("span", listing.folder === "all" ? (folder?.name || "미분류") : "", "library-folder-name small muted");
  row.append(grip(job.original_filename),check,details,folderName,state);
  return row;
}
function reviewingList() {
  return saving || selected.size || $("library-dialog").open || document.querySelector(".sorting") ||
    document.activeElement?.closest(".library-panel, .library-tree") ||
    $("library-query").value !== (paramsForPage().get("q") || "");
}
async function refresh(locate, background = false) {
  const token = ++generation;
  const params = paramsForPage();
  if (locate) params.set("locate",locate);
  const data = await json(endpoint + "?" + params);
  if (token !== generation || (background && reviewingList())) return;
  listing = data; selected.clear();
  params.delete("locate"); params.set("folder",data.folder);
  if (data.page === 1) params.delete("page"); else params.set("page",data.page);
  history.replaceState(history.state,"","/library?" + params);
  displayMenu(data, data.folder);
  $("library-title").textContent = systemFolders[data.folder] || data.folders.find(f=>f.id===data.folder).name;
  $("library-total").textContent = "완료 작업 " + data.total + "건";
  $("library-query").value = params.get("q") || ""; $("library-status").value = params.get("status") || "";
  $("delete-folder").hidden = !!systemFolders[data.folder];
  $("library-rows").replaceChildren(...data.items.map(jobRow));
  $("library-empty").textContent = params.has("q") || params.has("status") ? "검색 조건에 맞는 작업이 없습니다." : "이 폴더에 담긴 작업이 없습니다.";
  $("library-empty").hidden = data.items.length > 0;
  $("library-page").textContent = data.page + " / " + data.pages;
  $("library-prev").disabled = data.page === 1; $("library-next").disabled = data.page === data.pages;
  updateSelection();
  if (data.folder_missing) notice("폴더가 삭제되어 모든 폴더를 열었습니다.");
  if (locate) {
    const row = Array.from($("library-rows").children).find(r=>r.dataset.id===locate);
    (data.folder_missing ? null : row?.querySelector("a"))?.focus();
    if (!row || data.folder_missing) $("library-title").focus();
    history.replaceState(null,"",location.href);
  }
}

async function edit(url, method, body, success, after) {
  if (saving || !menu) return;
  saving = true;
  generation++;
  try {
    await api(endpoint + url,{method,headers:{"Content-Type":"application/json"},
      ...(body ? {body:JSON.stringify({...body,revision:menu.revision})} : {})});
    await refresh();
    notice(success);
    after?.();
  } catch (err) {
    try { await refresh(); notice(err.message + " 최신 목록을 불러왔습니다."); }
    catch { notice(err.message + " 새로고침하여 저장 결과를 확인해 주세요."); }
  } finally {
    saving = false;
    updateSelection();
  }
}
function sortable(container, folders) {
  enableReorder(container,folders,(ids,id,position) => {
    const from = Array.from(container.children).findIndex(r=>r.dataset.id===id);
    const changed = ids.slice(Math.min(from,position),Math.max(from,position)+1);
    edit("/order","PUT",{view:folders ? "folders" : listing.folder,ids:changed},
      (folders ? "폴더" : "작업") + " 순서를 변경했습니다. " + (position+1) + "번째입니다.",
      () => Array.from(container.children).find(r=>r.dataset.id===id)?.querySelector(".grip").focus());
  });
}
function changePage(step) {
  const p = paramsForPage(); p.set("page",listing.page+step); location.assign("/library?" + p);
}
function initView() {
  sortable($("library-rows"),false);
  $("library-prev").onclick = () => changePage(-1); $("library-next").onclick = () => changePage(1);
  $("library-search").onsubmit = event => {
    event.preventDefault();
    const p = new URLSearchParams({folder:listing?.folder || "all"});
    if ($("library-query").value.trim()) p.set("q",$("library-query").value.trim());
    if ($("library-status").value) p.set("status",$("library-status").value);
    location.assign("/library?" + p);
  };
  $("library-status").onchange = () => $("library-search").requestSubmit();
  $("library-all").onchange = event => {
    const checked = event.target.checked;
    for (const row of $("library-rows").children) {
      row.querySelector("input").checked = checked;
      if (checked) selected.add(row.dataset.id); else selected.delete(row.dataset.id);
    }
    updateSelection();
  };
  const dialog = $("library-dialog"), target = $("library-target"), name = $("library-name");
  let mode;
  function showName() {
    const needsName = mode === "create" || (mode === "move" && target.value === "new");
    $("name-label").hidden = !needsName; name.required = needsName;
  }
  function open(value) {
    if (!listing || saving) return;
    mode = value; name.value = "";
    target.replaceChildren(new Option("미분류","unfiled"),...menu.folders.map(f=>new Option(f.name,f.id)),new Option("새 폴더에 담기","new"));
    $("library-dialog-title").textContent = {move:"선택한 작업 이동",create:"새 폴더",remove:"폴더 삭제"}[mode];
    $("library-submit").textContent = {move:"이동",create:"만들기",remove:"폴더 삭제"}[mode];
    $("target-label").hidden = mode !== "move"; $("library-delete-note").hidden = mode !== "remove";
    showName(); dialog.showModal();
    (mode === "create" ? name : mode === "remove" ? $("library-dismiss") : target).focus();
  }
  $("add-folder").onclick = () => open("create"); $("move-jobs").onclick = () => open("move");
  $("delete-folder").onclick = () => open("remove"); target.onchange = showName;
  $("library-dismiss").onclick = () => dialog.close();
  $("library-edit").onsubmit = event => {
    event.preventDefault();
    if (name.required && !name.value.trim()) { name.focus(); return; }
    const ids = listing.items.map(j=>j.job_id).filter(id=>selected.has(id));
    dialog.close();
    if (mode === "remove") edit("/folders/"+listing.folder+"?revision="+menu.revision,"DELETE",null,"폴더를 삭제했습니다. 작업은 미분류에 보관했습니다.");
    else if (mode === "create" || target.value === "new") edit("/folders","POST",{name:name.value.trim(),ids:mode==="move"?ids:[]},"폴더를 만들었습니다.");
    else edit("/move","POST",{target:target.value,ids},"선택한 작업을 이동했습니다.");
  };
}
export function initLibrary() {
  sortable($("library-folders"),true);
  initView();
  poll(async signal => {
    if (!listing || reviewingList()) return;
    const latest = await json(endpoint + "/folders", {signal});
    if (!signal.aborted && latest.revision !== menu.revision && !reviewingList()) {
      await refresh(null, true);
    }
  }, error => notice(error.message), 15000);
  const reload = () => refresh(new URLSearchParams(location.search).get("locate") || history.state?.libraryFocus).catch(err=>notice(err.message));
  reload();
  window.addEventListener("pageshow",event=>{ if (event.persisted) reload(); });
}
