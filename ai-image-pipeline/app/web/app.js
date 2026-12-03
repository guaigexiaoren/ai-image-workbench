/* AI换图审核台：原生 JS，无构建。 */

const QC_LABELS = {
  person_identity_pose: "1 人物/动作",
  outfit_match: "2 搭配",
  background: "3 背景",
  garment_shape: "4 版型",
  garment_details: "5 细节",
  wearing_logic: "6 穿着",
  lighting: "7 光影",
  face_identity: "8 人脸身份",
};

const FILTERS = [
  ["all", "全部"],
  ["NEEDS_REVIEW", "待复核"],
  ["UNKNOWN_BILLING", "计费不明"],
  ["DONE", "已发布"],
  ["REDO_QUEUED", "重做中"],
];

let currentFilter = "all";
let currentProject = "";
let currentFrom = "";
let currentTo = "";
let projects = [];
let pollTimer = null;

function getCookie(name) {
  return document.cookie.split(";").map(s => s.trim()).find(s => s.startsWith(name + "="))?.split("=").slice(1).join("=") || "";
}

function esc(value) {
  return String(value == null ? "" : value)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

function fmtTime(value) {
  if (!value) return "";
  const d = new Date(value);
  if (isNaN(d.getTime())) return String(value);
  const pad = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

async function api(path, options = {}) {
  const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
  const csrf = getCookie("review_csrf");
  if (csrf) headers["X-Review-Token"] = csrf;
  const response = await fetch(path, Object.assign({ credentials: "same-origin" }, options, { headers }));
  if (!response.ok) {
    let message = response.status + " " + response.statusText;
    try {
      const data = await response.json();
      if (data.error) message = data.error;
    } catch (e) { /* ignore */ }
    throw new Error(message);
  }
  const type = response.headers.get("content-type") || "";
  return type.includes("json") ? response.json() : response.text();
}

function statusBadge(status, label) {
  return `<span class="badge ${esc(status)}">${esc(label || status)}</span>`;
}

function qcBadge(overall) {
  if (!overall) return '<span class="muted">-</span>';
  if (overall === "manual_pass") return '<span class="badge DONE">人工通过</span>';
  const cls = overall === "pass" ? "DONE" : overall === "fail" ? "UNKNOWN_BILLING" : "NEEDS_REVIEW";
  return `<span class="badge ${cls}">${esc(overall)}</span>`;
}

function openModal(src) {
  document.getElementById("modal-img").src = src;
  document.getElementById("modal").classList.remove("hidden");
}

function closeModal(event) {
  if (event && event.target && event.target.id === "modal-img") return;
  document.getElementById("modal").classList.add("hidden");
}

async function loadOverview() {
  try {
    const data = await api("/api/overview");
    const counts = data.counts || {};
    projects = data.projects || [];
    const total = Object.values(counts).reduce((a, b) => a + b, 0);
    document.getElementById("overview").innerHTML = `
      <span>总任务 <b>${total}</b></span>
      <span>待复核 <b>${counts.NEEDS_REVIEW || 0}</b></span>
      <span>计费不明 <b>${counts.UNKNOWN_BILLING || 0}</b></span>
      <span>已发布 <b>${counts.DONE || 0}</b></span>
      <span>今日付费调用 <b>${data.paid_calls_today || 0}</b></span>`;
    const openAlerts = (data.alerts || []).length;
    const app = document.getElementById("app");
    const old = document.getElementById("alert-banner");
    if (old) old.remove();
    if (openAlerts) {
      const banner = document.createElement("div");
      banner.id = "alert-banner";
      banner.className = "banner amber";
      const kinds = [...new Set((data.alerts || []).map(a => a.kind))].join("、");
      banner.textContent = `有 ${openAlerts} 条未解决告警：${kinds}（缺图/缺脸请补齐素材）`;
      app.prepend(banner);
    }
  } catch (e) {
    document.getElementById("overview").textContent = "概览加载失败: " + e.message;
  }
}

function setFilter(value) {
  currentFilter = value;
  document.querySelectorAll("[data-filter]").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.filter === value);
  });
  loadList();
}

function setProject(value) {
  currentProject = value;
  loadList();
}

function setDateRange() {
  currentFrom = byId("filter-from").value;
  currentTo = byId("filter-to").value;
  loadList();
}

async function loadList() {
  const app = document.getElementById("app");
  const projectOptions = projects.map(p =>
    `<option value="${esc(p)}" ${p === currentProject ? "selected" : ""}>${esc(p)}</option>`
  ).join("");
  const toolbar = `<div class="toolbar">
    ${FILTERS.map(([value, label]) =>
      `<button data-filter="${value}" class="${value === currentFilter ? "active" : ""}" onclick="setFilter('${value}')">${label}</button>`
    ).join("")}
    <span class="sep"></span>
    <select onchange="setProject(this.value)">
      <option value="">全部项目</option>${projectOptions}
    </select>
    <span class="small muted">更新于</span>
    <input type="date" id="filter-from" value="${esc(currentFrom)}" onchange="setDateRange()">
    <span class="small muted">至</span>
    <input type="date" id="filter-to" value="${esc(currentTo)}" onchange="setDateRange()">
    <span class="spacer"></span>
    <button onclick="loadOverview().then(loadList)">刷新</button>
  </div>`;

  const params = new URLSearchParams({ status: currentFilter, limit: "200" });
  if (currentProject) params.set("project", currentProject);
  if (currentFrom) params.set("from", currentFrom);
  if (currentTo) params.set("to", currentTo);
  try {
    const data = await api(`/api/tasks?${params.toString()}`);
    const tasks = data.tasks || [];
    const rows = tasks.map(t => {
      const thumbSlot = t.has_final ? "final" : "model";
      return `<tr class="clickable" onclick="location.href='/task/${t.id}'">
        <td><img class="thumb" src="/img/${t.id}/${thumbSlot}" loading="lazy" onerror="this.style.visibility='hidden'"></td>
        <td><div><b>${esc(t.project)}</b> / ${esc(t.sku)}</div>
            <div class="muted small mono">${esc(t.model_name)}</div></td>
        <td>${statusBadge(t.status, t.status_label)}</td>
        <td>${t.attempt + 1}</td>
        <td>${qcBadge(t.qc_overall)}</td>
        <td class="error-text" title="${esc(t.last_error || "")}">${esc(t.last_error || "")}</td>
        <td class="small muted">${esc(fmtTime(t.updated_at))}</td>
      </tr>`;
    }).join("");
    app.innerHTML = toolbar + `<div class="table-wrap"><table>
      <thead><tr><th>预览</th><th>项目 / 货号</th><th>状态</th><th>轮次</th><th>质检</th><th>错误</th><th>更新时间</th></tr></thead>
      <tbody>${rows || `<tr><td colspan="7" class="muted" style="text-align:center;padding:40px">暂无任务。把素材放进根目录后等待扫描。</td></tr>`}</tbody>
    </table></div>`;
  } catch (e) {
    app.innerHTML = toolbar + `<div class="banner red">加载失败: ${esc(e.message)}</div>`;
  }
}

function figure(src, label) {
  return `<figure>
    <img src="${src}" loading="lazy" onclick="openModal('${src}')" onerror="this.style.opacity='.25'">
    <figcaption>${esc(label)}</figcaption>
  </figure>`;
}

function renderQc(qc) {
  if (!qc || !qc.items) return '<div class="muted">暂无质检结果</div>';
  const rows = Object.entries(QC_LABELS).filter(([key]) => qc.items[key]).map(([key, label]) => {
    const item = qc.items[key] || {};
    return `<tr>
      <td>${label}</td>
      <td class="verdict ${esc(item.verdict || "")}">${esc(item.verdict || "-")}</td>
      <td>${esc(item.severity == null ? "" : item.severity)}</td>
      <td>${esc(item.reason || "")}</td>
      <td class="small muted">${esc(item.evidence || "")}</td>
    </tr>`;
  }).join("");
  const advice = qc.retry_advice ? `<div class="small" style="margin-top:8px"><b>重试建议：</b>${esc(qc.retry_advice)}</div>` : "";
  return `<table class="qc-table">
    <thead><tr><th>检查项</th><th>判定</th><th>严重度</th><th>理由</th><th>证据</th></tr></thead>
    <tbody>${rows}</tbody></table>${advice}`;
}

function renderCalls(calls) {
  if (!calls || !calls.length) return '<div class="muted">暂无调用记录</div>';
  return `<div class="table-wrap"><table>
    <thead><tr><th>#</th><th>阶段</th><th>模型</th><th>状态</th><th>HTTP</th><th>发送时间</th><th>错误</th></tr></thead>
    <tbody>${calls.map(c => `<tr>
      <td>${c.id}</td><td>${esc(c.stage)}</td><td class="mono">${esc(c.model)}</td>
      <td>${esc(c.state)}</td><td>${esc(c.http_status || "")}</td>
      <td class="small">${esc(fmtTime(c.sent_at))}</td>
      <td class="small error-text" title="${esc(c.error || "")}">${esc((c.error || "").slice(0, 160))}</td>
    </tr>`).join("")}</tbody></table></div>`;
}

function renderDecisions(decisions) {
  if (!decisions || !decisions.length) return '<div class="muted">暂无人工操作</div>';
  return `<div class="table-wrap"><table>
    <thead><tr><th>时间</th><th>操作</th><th>从</th><th>到</th><th>备注</th></tr></thead>
    <tbody>${decisions.map(d => `<tr>
      <td class="small">${esc(fmtTime(d.created_at))}</td><td>${esc(d.action)}</td>
      <td>${esc(d.from_status || "")}</td><td>${esc(d.to_status || "")}</td>
      <td class="small">${esc(d.note || "")}</td>
    </tr>`).join("")}</tbody></table></div>`;
}

function actionBar(t) {
  const id = t.id;
  if (t.status === "NEEDS_REVIEW" && !t.final_path) {
    return `<div class="actionbar">
      <span class="error-text" style="max-width:none">该任务没有生成成品（模特图人脸不可用或素材不足）。请换模特图/人脸图后重新生成，或放弃。</span>
      <span class="spacer"></span>
      <button class="warn" onclick="decide(${id}, 'redo', null, 'prompt')">换图后重新生成</button>
      <button class="danger" onclick="decide(${id}, 'abandon')">放弃</button>
    </div>`;
  }
  if (t.status === "NEEDS_REVIEW") {
    return `<div class="actionbar">
      <button class="primary" onclick="decide(${id}, 'approve')">通过并发布</button>
      <button class="warn" onclick="decide(${id}, 'redo', null, 'generate')">重新生成（1 次付费）</button>
      <textarea id="note-input" rows="2" placeholder="给下一轮的具体要求，例如：纽扣要 3 组双排；领口要圆领包边；不要改背景"></textarea>
      <button class="warn" onclick="decide(${id}, 'redo_with_note', byId('note-input').value, 'generate')">带备注重新生成</button>
      <span class="spacer"></span>
      <button class="danger" onclick="decide(${id}, 'abandon')">放弃</button>
    </div>`;
  }
  if (t.status === "UNKNOWN_BILLING") {
    return `<div class="actionbar">
      <span class="error-text" style="max-width:none">上次付费请求结果不明，系统不会自动重发。请先到 88API 控制台核对用量，再决定。</span>
      <span class="spacer"></span>
      <button class="warn" onclick="decide(${id}, 'redo', null, 'generate')">确认失败，授权重新生成</button>
      <button class="danger" onclick="decide(${id}, 'abandon')">放弃</button>
    </div>`;
  }
  return "";
}

function byId(id) { return document.getElementById(id); }

async function loadDetail(id) {
  const app = document.getElementById("app");
  try {
    const t = await api(`/api/tasks/${id}`);
    const clothing = (t.clothing_paths || []).map((_, i) => {
      const r = (t.clothing_roles || [])[i] || {};
      const label = r.role
        ? `${r.part || ""}${r.role}${r.group === "整体" ? "整体" : "细节"}`
        : `衣服图 ${i + 1}`;
      return figure(`/img/${id}/garment/${i}`, label);
    }).join("");
    const faces = (t.face_paths && t.face_paths.length)
      ? t.face_paths
      : (t.face_path ? [t.face_path] : []);
    const faceFigures = faces.map((_, i) =>
      figure(`/img/${id}/face/${i}`, `人脸图 ${i + 1}`)
    ).join("");
    let banner = "";
    if (t.status === "UNKNOWN_BILLING") {
      banner = `<div class="banner red"><b>计费不明：</b>${esc(t.last_error || "上次付费请求结果未知")}。系统不会自动重发，请人工处置。</div>`;
    } else if (t.status === "NEEDS_REVIEW" && t.last_error) {
      banner = `<div class="banner amber"><b>需要处理：</b>${esc(t.last_error)}</div>`;
    }

    app.innerHTML = `
      ${banner}
      <div class="detail-head">
        <h2>${esc(t.project)} / ${esc(t.task_type || "")} / ${esc(t.sku)} ${statusBadge(t.status, t.status_label)}</h2>
        <div class="detail-meta">
          <span>任务 #${t.id}</span>
          <span>类型 ${esc(t.task_type || "-")}</span>
          <span>轮次 ${t.attempt + 1}</span>
          <span>质检 ${esc(t.qc_overall || "-")}</span>
          <span class="mono">key ${esc(t.task_key)}</span>
          <span>更新 ${esc(fmtTime(t.updated_at))}</span>
          <span><a href="/">← 返回列表</a></span>
        </div>
      </div>
      <div class="grid3">
        <div class="card"><h3>输入：模特图 / 人脸图</h3><div class="img-grid">
          ${figure(`/img/${id}/model`, "模特原图")}
          ${faceFigures || '<span class="muted">无</span>'}
        </div></div>
        <div class="card"><h3>一次生成成品</h3><div class="img-grid">
          ${t.final_path ? figure(`/img/${id}/final`, "成品") : '<span class="muted">尚未生成成品</span>'}
        </div></div>
        <div class="card"><h3>参考：衣服图（${(t.clothing_paths || []).length} 张）</h3><div class="img-grid">${clothing}</div></div>
      </div>

      <div class="card" style="margin-top:16px"><h3>成品质检（8 项）</h3>${renderQc(t.qc_json)}</div>

      <div class="card" style="margin-top:16px"><h3>服装分析 / 参考图计划</h3>
        <details><summary>换脸参考选择</summary><pre>${esc(JSON.stringify({
          face_visible: (t.prompt_json || {}).face_visible,
          face_view: (t.prompt_json || {}).face_view,
          generation_face: (t.prompt_json || {}).generation_face,
          reason: (t.prompt_json || {}).face_select_reason,
          confidence: (t.prompt_json || {}).face_select_confidence,
          warning: (t.prompt_json || {}).face_select_warning,
        }, null, 2))}</pre></details>
        <details><summary>服装关键词与长度</summary><pre>${esc(JSON.stringify({garment_keywords: t.garment_keywords, length_hint: t.length_hint}, null, 2))}</pre></details>
        <details><summary>参考图计划</summary><pre>${esc(JSON.stringify((t.prompt_json || {}).reference_plan || [], null, 2))}</pre></details>
        <details><summary>一次生成提示词 / 原始 JSON</summary><pre>${esc((t.prompt_json || {}).one_shot_prompt || JSON.stringify(t.prompt_json || {}, null, 2))}</pre></details>
      </div>

      <div class="card" style="margin-top:16px"><h3>API 调用台账</h3>${renderCalls(t.api_calls)}
        <details><summary>原始质检 JSON</summary><pre>${esc(JSON.stringify(t.qc_json || {}, null, 2))}</pre></details>
      </div>

      <div class="card" style="margin-top:16px"><h3>人工操作记录</h3>${renderDecisions(t.decisions)}</div>
      ${actionBar(t)}
    `;
  } catch (e) {
    app.innerHTML = `<div class="banner red">加载详情失败: ${esc(e.message)}</div>`;
  }
}

async function decide(id, action, note, fromStage) {
  const messages = {
    approve: "确认通过并发布到 AI成品？",
    abandon: "确认放弃这个任务？",
    redo: "重新生成会产生 1 次付费调用，确认继续？",
    redo_with_note: "带备注重新生成会产生 1 次付费调用，确认继续？",
  };
  if (messages[action] && !confirm(messages[action])) return;
  try {
    await api(`/api/tasks/${id}/decision`, {
      method: "POST",
      body: JSON.stringify({ action, note: note || null, from_stage: fromStage || null }),
    });
    await loadDetail(id);
  } catch (e) {
    alert("操作失败: " + e.message);
  }
}

async function boot() {
  if (location.search.includes("token=")) {
    const url = new URL(location.href);
    url.searchParams.delete("token");
    history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
  const match = location.pathname.match(/^\/task\/(\d+)/);
  await loadOverview();
  if (match) {
    if (pollTimer) clearInterval(pollTimer);
    await loadDetail(Number(match[1]));
  } else {
    await loadList();
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => { loadOverview(); loadList(); }, 5000);
  }
}

boot();
