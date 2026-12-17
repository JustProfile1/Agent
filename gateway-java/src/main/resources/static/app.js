(() => {
  const state = {
    token: localStorage.getItem("rag_jwt") || "",
    user: null,
    history: [],
  };

  const $ = (id) => document.getElementById(id);

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (state.token) {
      headers.set("Authorization", `Bearer ${state.token}`);
    }
    if (options.json !== undefined) {
      headers.set("Content-Type", "application/json");
      options.body = JSON.stringify(options.json);
    }
    const resp = await fetch(path, { ...options, headers });
    const contentType = resp.headers.get("content-type") || "";
    const data = contentType.includes("application/json")
      ? await resp.json()
      : await resp.text();
    if (!resp.ok) {
      const msg = typeof data === "object" && data?.error ? data.error : `HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return data;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showAuthError(msg) {
    const el = $("auth-error");
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function enterApp(user) {
    state.user = user;
    $("auth-screen").classList.add("hidden");
    $("app-shell").classList.remove("hidden");
    $("tenant-pill").textContent = `tenant: ${user.tenantId}`;
    $("user-card").innerHTML = `<strong>${escapeHtml(user.displayName)}</strong><br/>@${escapeHtml(user.username)} · <span class="pill pill-indigo">${escapeHtml(user.role)}</span>`;

    const isAdmin = user.role === "ADMIN";
    document.querySelectorAll(".admin-only").forEach((node) => {
      node.classList.toggle("hidden", !isAdmin);
    });
    loadDocuments();
    if (isAdmin) {
      loadCanaryVersions();
    }
  }

  function logout() {
    state.token = "";
    state.user = null;
    state.history = [];
    localStorage.removeItem("rag_jwt");
    $("app-shell").classList.add("hidden");
    $("auth-screen").classList.remove("hidden");
  }

  // --- Auth Tabs & Forms ---
  document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-auth-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.authTab;
      $("login-form").classList.toggle("hidden", tab !== "login");
      $("bootstrap-form").classList.toggle("hidden", tab !== "bootstrap");
      $("auth-error").classList.add("hidden");
    });
  });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("auth-error").classList.add("hidden");
    try {
      const res = await api("/api/auth/login", {
        method: "POST",
        json: {
          username: $("login-username").value.trim(),
          password: $("login-password").value,
        },
      });
      state.token = res.token;
      localStorage.setItem("rag_jwt", res.token);
      enterApp(res.user);
    } catch (err) {
      showAuthError(err.message);
    }
  });

  $("bootstrap-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("auth-error").classList.add("hidden");
    try {
      const res = await api("/api/auth/bootstrap", {
        method: "POST",
        json: {
          tenantId: $("boot-tenant-id").value.trim(),
          tenantName: $("boot-tenant-name").value.trim(),
          username: $("boot-username").value.trim(),
          displayName: $("boot-display").value.trim(),
          password: $("boot-password").value,
        },
      });
      state.token = res.token;
      localStorage.setItem("rag_jwt", res.token);
      enterApp(res.user);
    } catch (err) {
      showAuthError(err.message);
    }
  });

  $("logout-btn").addEventListener("click", logout);

  // --- Navigation ---
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const view = btn.dataset.view;
      document.querySelectorAll(".view-panel").forEach((panel) => {
        panel.classList.toggle("hidden", panel.id !== `view-${view}`);
      });
      if (view === "kb") {
        loadDocuments();
        if (state.user?.role === "ADMIN") loadCanaryVersions();
      } else if (view === "tickets") {
        loadTickets();
      } else if (view === "admin") {
        loadAdminDashboard();
      }
    });
  });

  // --- View 1: Chat + Citations + Trace Waterfall ---
  function renderWaterfall(trace) {
    const lat = trace?.stage_latencies_ms || {};
    const cacheMs = Number(lat.cache || 0);
    const recallMs = Number(lat.dense_recall || 0) + Number(lat.bm25_recall || 0);
    const rrfMs = Number(lat.rrf_coarse || 0);
    const rerankMs = Number(lat.rerank || 0);
    const genMs = Number(lat.generation || 0);
    const totalMs = Math.max(0.1, Number(lat.total || (cacheMs + recallMs + rrfMs + rerankMs + genMs)));
    const pct = (v) => Math.max(v > 0 ? 3 : 0, (v / totalMs) * 100).toFixed(1);

    return `
      <div class="waterfall-box">
        <div>
          <strong>Trace:</strong> <code>${escapeHtml(trace?.trace_id || "-")}</code> ·
          <strong>版本:</strong> ${escapeHtml(trace?.index_version || "v1")} ${trace?.canary_routed ? '<span class="pill pill-amber">CANARY</span>' : ""} ·
          <strong>缓存:</strong> ${trace?.cache_hit ? `<span class="pill pill-green">HIT (${escapeHtml(trace.cache_match_type)})</span>` : "MISS"} ·
          <strong>置信度:</strong> ${Number(trace?.top_confidence || 0).toFixed(3)} / 阈值 ${Number(trace?.dynamic_threshold || 0).toFixed(3)}
        </div>
        <div class="waterfall-bar">
          <div class="wf-seg wf-cache" style="width:${pct(cacheMs)}%" title="Cache ${cacheMs}ms"></div>
          <div class="wf-seg wf-recall" style="width:${pct(recallMs)}%" title="Dense+BM25 ${recallMs.toFixed(1)}ms"></div>
          <div class="wf-seg wf-rrf" style="width:${pct(rrfMs)}%" title="RRF+Coarse ${rrfMs}ms"></div>
          <div class="wf-seg wf-rerank" style="width:${pct(rerankMs)}%" title="Rerank ${rerankMs}ms"></div>
          <div class="wf-seg wf-gen" style="width:${pct(genMs)}%" title="Gen ${genMs}ms"></div>
        </div>
        <div class="wf-legend">
          <span>🟢 Cache ${cacheMs.toFixed(1)}ms</span>
          <span>🔵 Dense+BM25 ${recallMs.toFixed(1)}ms</span>
          <span>🟣 RRF+粗排 ${rrfMs.toFixed(1)}ms</span>
          <span>🟠 Rerank ${rerankMs.toFixed(1)}ms</span>
          <span>🔷 生成 ${genMs.toFixed(1)}ms</span>
          <span><strong>总计 ${totalMs.toFixed(1)}ms</strong></span>
        </div>
      </div>
    `;
  }

  function appendChatMessage(role, htmlContent) {
    const box = $("chat-messages");
    const empty = box.querySelector(".empty-state");
    if (empty) empty.remove();
    const div = document.createElement("div");
    div.className = `msg ${role === "user" ? "msg-user" : "msg-bot"}`;
    div.innerHTML = htmlContent;
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
    return div;
  }

  $("chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("chat-input");
    const question = input.value.trim();
    if (!question) return;

    // Fixed topK parsing (bounded integer 1..20)
    const rawTopK = parseInt($("chat-topk").value, 10);
    const topK = Number.isFinite(rawTopK) ? Math.max(1, Math.min(20, rawTopK)) : 5;
    const canaryHeader = $("chat-canary").value || null;
    const bypassCache = $("chat-bypass-cache").checked;

    appendChatMessage("user", escapeHtml(question));
    input.value = "";
    const sendBtn = $("chat-send-btn");
    sendBtn.disabled = true;

    try {
      const res = await api("/api/chat/query", {
        method: "POST",
        json: {
          question,
          topK,
          history: state.history.slice(-6),
          canaryHeader,
          bypassCache,
        },
      });

      state.history.push({ role: "user", content: question });
      state.history.push({ role: "assistant", content: res.answer || "" });

      const ticketBanner = res.human_ticket_created
        ? `<div class="pill pill-amber" style="margin-top:8px;">🎧 ${escapeHtml(res.human_ticket_message || "已自动转人工工单")}</div>`
        : "";

      const citationsHtml = (res.citations || [])
        .map((c) => {
          const lineStart = c.lines?.[0] ?? 1;
          const lineEnd = c.lines?.[1] ?? lineStart;
          return `
            <div class="citation-card">
              <div class="citation-head">
                <div>
                  <strong>[${c.index}] ${escapeHtml(c.title || c.source)}</strong>
                  <span class="muted"> · ${escapeHtml(c.section_path || "")} · 行 ${lineStart}-${lineEnd}</span>
                </div>
                <button class="btn btn-secondary btn-xs preview-cit-btn"
                        data-doc-id="${escapeHtml(c.doc_id)}"
                        data-title="${escapeHtml(c.title || c.source)}"
                        data-start="${lineStart}"
                        data-end="${lineEnd}">定位原文</button>
              </div>
              <div class="citation-quote">${escapeHtml(c.quote || "")}</div>
            </div>
          `;
        })
        .join("");

      const node = appendChatMessage(
        "bot",
        `
          <div class="msg-answer">${escapeHtml(res.answer || "")}</div>
          ${ticketBanner}
          ${citationsHtml ? `<div class="citations-box">${citationsHtml}</div>` : ""}
          ${renderWaterfall(res.trace)}
          <div class="feedback-bar">
            <span class="muted">此回答是否有帮助？</span>
            <button class="btn btn-secondary btn-xs fb-btn" data-vote="UP">👍 有帮助</button>
            <button class="btn btn-secondary btn-xs fb-btn" data-vote="DOWN">👎 纠错/标记 Bad Case</button>
            <span class="fb-status muted"></span>
          </div>
        `
      );

      node.querySelectorAll(".preview-cit-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          openSourcePreview(
            btn.dataset.docId,
            btn.dataset.title,
            parseInt(btn.dataset.start, 10),
            parseInt(btn.dataset.end, 10)
          );
        });
      });

      node.querySelectorAll(".fb-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const vote = btn.dataset.vote;
          let comment = "";
          let expectedAnswer = "";
          if (vote === "DOWN") {
            comment = prompt("请简要描述问题（如召回缺失、切片不全或回答有误）：") || "";
            expectedAnswer = prompt("期望的正确答案（可选，用于 RAGAS 评测集）：") || "";
          }
          try {
            await api("/api/feedback", {
              method: "POST",
              json: {
                traceId: res.trace_id || res.trace?.trace_id || "unknown",
                question,
                answer: res.answer || "",
                expectedAnswer,
                vote,
                comment,
              },
            });
            node.querySelector(".fb-status").textContent =
              vote === "UP" ? "已记录点赞反馈" : "已提交至管理员 Bad Case 审核队列";
          } catch (err) {
            node.querySelector(".fb-status").textContent = `提交失败: ${err.message}`;
          }
        });
      });
    } catch (err) {
      appendChatMessage("bot", `<div class="alert alert-error">请求失败：${escapeHtml(err.message)}</div>`);
    } finally {
      sendBtn.disabled = false;
    }
  });

  // --- Source Preview Modal with smooth scrollIntoView highlight ---
  async function openSourcePreview(docId, title, lineStart, lineEnd) {
    $("preview-title").textContent = `源文档定位预览：${title}`;
    $("preview-meta").textContent = `Document ID: ${docId} · 高亮行号: ${lineStart} - ${lineEnd}`;
    $("preview-body").innerHTML = `<div class="empty-state">正在加载源文档片段...</div>`;
    $("preview-modal").classList.remove("hidden");

    try {
      const data = await api(`/api/documents/${encodeURIComponent(docId)}/preview`, {
        method: "POST",
        json: { lineStart, lineEnd, contextLines: 15 },
      });
      const linesHtml = (data.lines || [])
        .map(
          (l) => `
          <div class="preview-line ${l.highlighted ? "highlighted" : ""}">
            <span class="line-num">${l.line_no}</span>
            <span>${escapeHtml(l.text)}</span>
          </div>`
        )
        .join("");
      $("preview-body").innerHTML = linesHtml || `<div class="empty-state">无可用文本预览</div>`;
      const firstHl = $("preview-body").querySelector(".preview-line.highlighted");
      if (firstHl) {
        firstHl.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    } catch (err) {
      $("preview-body").innerHTML = `<div class="alert alert-error" style="margin:16px;">预览加载失败：${escapeHtml(err.message)}</div>`;
    }
  }

  $("preview-close-btn").addEventListener("click", () => $("preview-modal").classList.add("hidden"));
  document.querySelector("#preview-modal .modal-backdrop").addEventListener("click", () => {
    $("preview-modal").classList.add("hidden");
  });

  // --- View 2: Knowledge Base & Canary ---
  async function loadDocuments() {
    try {
      const docs = await api("/api/documents");
      const tbody = $("docs-tbody");
      if (!docs.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="muted">暂无可访问文档，请在上方上传。</td></tr>`;
        return;
      }
      tbody.innerHTML = docs
        .map(
          (d) => `
          <tr>
            <td><strong>${escapeHtml(d.name)}</strong><br/><span class="muted">Priority: ${d.priority}</span></td>
            <td><span class="pill pill-indigo">${escapeHtml(d.visibility)}</span></td>
            <td>v${d.docVersion}<br/><code class="muted">${escapeHtml((d.contentHash || "").slice(0, 12))}</code></td>
            <td><span class="pill ${d.status === "INDEXED" ? "pill-green" : "pill-amber"}">${escapeHtml(d.status)}</span></td>
            <td>
              <button class="btn btn-secondary btn-xs doc-acl-btn" data-id="${escapeHtml(d.id)}" data-vis="${escapeHtml(d.visibility)}">改权限</button>
              <button class="btn btn-danger btn-xs doc-del-btn" data-id="${escapeHtml(d.id)}">删除</button>
            </td>
          </tr>`
        )
        .join("");

      tbody.querySelectorAll(".doc-del-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (!confirm("确认删除该文档并清理其向量/BM25索引？")) return;
          await api(`/api/documents/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
          loadDocuments();
        });
      });

      tbody.querySelectorAll(".doc-acl-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const vis = prompt("输入新可见性 (PRIVATE / SELECTED_USERS / TENANT_PUBLIC):", btn.dataset.vis);
          if (!vis) return;
          const grantsRaw = vis === "SELECTED_USERS" ? prompt("输入授权用户ID（逗号分隔）：", "") || "" : "";
          const grantedUserIds = grantsRaw
            .split(",")
            .map((s) => parseInt(s.trim(), 10))
            .filter((n) => Number.isFinite(n));
          try {
            await api(`/api/documents/${encodeURIComponent(btn.dataset.id)}/acl`, {
              method: "PATCH",
              json: { visibility: vis.trim().toUpperCase(), grantedUserIds },
            });
            loadDocuments();
          } catch (err) {
            alert(`权限修改失败: ${err.message}`);
          }
        });
      });
    } catch (err) {
      $("docs-tbody").innerHTML = `<tr><td colspan="5" class="alert-error">${escapeHtml(err.message)}</td></tr>`;
    }
  }

  $("refresh-docs-btn").addEventListener("click", loadDocuments);

  $("upload-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = $("upload-file").files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    fd.append("visibility", $("upload-visibility").value);
    fd.append("grantedUserIds", $("upload-grants").value.trim());
    fd.append("priority", $("upload-priority").value);
    if ($("upload-eff-from").value) fd.append("effectiveFrom", $("upload-eff-from").value);
    if ($("upload-eff-to").value) fd.append("effectiveTo", $("upload-eff-to").value);

    $("upload-status").textContent = "正在上传并提交增量建索任务...";
    try {
      const res = await api("/api/documents", { method: "POST", body: fd });
      $("upload-status").textContent = `已上传 ${res.name} (SHA-256: ${(res.contentHash || "").slice(0, 10)}...)，状态: ${res.status}`;
      $("upload-form").reset();
      loadDocuments();
    } catch (err) {
      $("upload-status").textContent = `上传失败: ${err.message}`;
    }
  });

  async function loadCanaryVersions() {
    try {
      const reg = await api("/api/admin/index/versions");
      const versionsText = (reg.versions || [])
        .map((v) => `${v.version}[${v.status}, docs=${v.doc_count}, chunks=${v.chunk_count}]`)
        .join(" | ");
      $("canary-summary").innerHTML = `
        <div><strong>Active:</strong> <span class="pill pill-green">${escapeHtml(reg.active_version)}</span>
        <strong>Canary:</strong> <span class="pill pill-amber">${escapeHtml(reg.canary_version || "未开启")} (${Math.round((reg.canary_ratio || 0) * 100)}%)</span></div>
        <div class="muted" style="margin-top:6px;">${escapeHtml(versionsText)}</div>
      `;
    } catch (err) {
      $("canary-summary").textContent = `索引版本服务暂不可用: ${err.message}`;
    }
  }

  $("btn-build-canary")?.addEventListener("click", async () => {
    await api("/api/admin/reindex", { method: "POST", json: { createNewVersion: true, asyncMode: false } });
    loadCanaryVersions();
  });

  $("canary-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/admin/index/canary", {
      method: "POST",
      json: {
        canaryVersion: $("canary-version-input").value.trim() || null,
        canaryRatio: parseFloat($("canary-ratio-input").value || "0"),
      },
    });
    loadCanaryVersions();
  });

  $("btn-promote-canary")?.addEventListener("click", async () => {
    await api("/api/admin/index/promote", { method: "POST", json: {} });
    loadCanaryVersions();
  });

  $("btn-rollback-version")?.addEventListener("click", async () => {
    await api("/api/admin/index/rollback", { method: "POST", json: {} });
    loadCanaryVersions();
  });

  // --- View 3: Support Tickets ---
  async function loadTickets() {
    const canHandle = state.user?.role === "ADMIN" || state.user?.role === "EMPLOYEE";
    const endpoint = canHandle ? "/api/support/queue" : "/api/support/mine";
    const container = $("tickets-list");
    try {
      const list = await api(endpoint);
      if (!list.length) {
        container.innerHTML = `<div class="card muted">当前暂无客服工单。</div>`;
        return;
      }
      container.innerHTML = list
        .map(
          (t) => `
          <div class="ticket-card">
            <div class="citation-head">
              <strong>工单 #${t.id} · <span class="pill ${t.status === "OPEN" ? "pill-amber" : "pill-green"}">${escapeHtml(t.status)}</span></strong>
              <code class="muted">Trace: ${escapeHtml(t.traceId)}</code>
            </div>
            <p style="margin:8px 0;"><strong>问题：</strong>${escapeHtml(t.question)}</p>
            ${t.agentAnswer ? `<p class="muted"><strong>人工回复：</strong>${escapeHtml(t.agentAnswer)}</p>` : ""}
            ${
              canHandle && t.status !== "CLOSED"
                ? `<div class="controls-inline" style="margin-top:8px;">
                     <button class="btn btn-primary btn-xs ticket-ans-btn" data-id="${t.id}">回复工单</button>
                     <button class="btn btn-secondary btn-xs ticket-close-btn" data-id="${t.id}">关闭工单</button>
                   </div>`
                : ""
            }
          </div>`
        )
        .join("");

      container.querySelectorAll(".ticket-ans-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const ans = prompt("请输入人工客服最终答复：");
          if (!ans) return;
          await api(`/api/support/${btn.dataset.id}/answer`, { method: "POST", json: { agentAnswer: ans } });
          loadTickets();
        });
      });

      container.querySelectorAll(".ticket-close-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api(`/api/support/${btn.dataset.id}/close`, { method: "POST" });
          loadTickets();
        });
      });
    } catch (err) {
      container.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
    }
  }

  $("refresh-tickets-btn").addEventListener("click", loadTickets);

  // --- View 4: Admin Metrics, Bad Cases & Users ---
  async function loadAdminDashboard() {
    try {
      const [summary, fbList, usersList] = await Promise.all([
        api("/api/admin/metrics/summary"),
        api("/api/admin/feedback"),
        api("/api/admin/users"),
      ]);

      $("kpi-grid").innerHTML = `
        <div class="kpi-card"><div class="kpi-label">总查询量</div><div class="kpi-value">${summary.totalQueries}</div></div>
        <div class="kpi-card"><div class="kpi-label">P50 / P95 端到端延迟</div><div class="kpi-value">${summary.p50Ms} / ${summary.p95Ms} ms</div></div>
        <div class="kpi-card"><div class="kpi-label">平均召回+精排耗时</div><div class="kpi-value">${summary.avgRecallRerankMs} ms</div></div>
        <div class="kpi-card"><div class="kpi-label">缓存命中率 / 拒答率</div><div class="kpi-value">${(summary.cacheHitRate * 100).toFixed(1)}% / ${(summary.refusalRate * 100).toFixed(1)}%</div></div>
      `;

      $("traces-tbody").innerHTML = (summary.recentTraces || [])
        .map(
          (tr) => `
          <tr>
            <td><code>${escapeHtml((tr.traceId || "").slice(0, 12))}</code></td>
            <td>${escapeHtml(tr.questionPreview || "")}</td>
            <td>${escapeHtml(tr.indexVersion)}${tr.canaryRouted ? " (C)" : ""}</td>
            <td>${tr.cacheHit ? "HIT" : "MISS"}</td>
            <td>${tr.recallMs} / ${tr.rerankMs} / <strong>${tr.totalMs} ms</strong></td>
            <td>${tr.confidenceScore}</td>
            <td>${tr.refused ? '<span class="pill pill-red">拒答</span>' : `<span class="pill pill-green">${tr.evidenceCount} 引用</span>`}</td>
          </tr>`
        )
        .join("") || `<tr><td colspan="7" class="muted">暂无查询追踪记录。</td></tr>`;

      $("feedback-admin-list").innerHTML = fbList
        .map(
          (fb) => `
          <div class="ticket-card">
            <div class="citation-head">
              <strong>#${fb.id} · ${fb.vote === "UP" ? "👍" : "👎"} · <span class="pill pill-indigo">${escapeHtml(fb.status)}</span> ${fb.badCaseCategory ? `<span class="pill pill-red">${escapeHtml(fb.badCaseCategory)}</span>` : ""}</strong>
              <code class="muted">Trace: ${escapeHtml(fb.traceId)}</code>
            </div>
            <p style="margin:6px 0;"><strong>问题：</strong>${escapeHtml(fb.question)}</p>
            ${fb.comment ? `<p class="muted"><strong>用户备注：</strong>${escapeHtml(fb.comment)}</p>` : ""}
            ${
              fb.status === "PENDING"
                ? `<div class="controls-inline" style="margin-top:8px;">
                     <button class="btn btn-primary btn-xs fb-approve-btn" data-id="${fb.id}">审核通过 (入库 Bad Case)</button>
                     <button class="btn btn-secondary btn-xs fb-reject-btn" data-id="${fb.id}">驳回</button>
                   </div>`
                : `<p class="muted">审核备注：${escapeHtml(fb.reviewNote || "-")}</p>`
            }
          </div>`
        )
        .join("") || `<div class="muted">暂无用户反馈记录。</div>`;

      $("feedback-admin-list").querySelectorAll(".fb-approve-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const cat = prompt("归因分类 (RETRIEVAL_MISS / CHUNKING_ISSUE / RERANK_ERROR / HALLUCINATION / KNOWLEDGE_GAP):", "RETRIEVAL_MISS");
          const note = prompt("审核备注与修复建议：", "补充评测集样本");
          await api(`/api/admin/feedback/${btn.dataset.id}/review`, {
            method: "POST",
            json: { status: "APPROVED", badCaseCategory: cat || "KNOWLEDGE_GAP", reviewNote: note || "" },
          });
          loadAdminDashboard();
        });
      });

      $("feedback-admin-list").querySelectorAll(".fb-reject-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api(`/api/admin/feedback/${btn.dataset.id}/review`, {
            method: "POST",
            json: { status: "REJECTED", reviewNote: "与事实不符，驳回" },
          });
          loadAdminDashboard();
        });
      });

      $("users-list").innerHTML = usersList
        .map((u) => `<span class="pill pill-indigo">#${u.id} ${escapeHtml(u.username)} (${escapeHtml(u.role)})</span>`)
        .join("");
    } catch (err) {
      $("kpi-grid").innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
    }
  }

  $("refresh-admin-btn").addEventListener("click", loadAdminDashboard);

  $("export-badcases-btn").addEventListener("click", async () => {
    const jsonl = await api("/api/admin/feedback/bad-cases/export");
    const blob = new Blob([jsonl], { type: "application/x-ndjson;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `bad_cases_${state.user?.tenantId || "tenant"}.jsonl`;
    a.click();
    URL.revokeObjectURL(url);
  });

  $("create-user-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/admin/users", {
        method: "POST",
        json: {
          username: $("new-user-name").value.trim(),
          displayName: $("new-user-display").value.trim(),
          password: $("new-user-pass").value,
          role: $("new-user-role").value,
        },
      });
      $("create-user-form").reset();
      loadAdminDashboard();
    } catch (err) {
      alert(`创建成员失败: ${err.message}`);
    }
  });

  // Restore session on page reload
  if (state.token) {
    api("/api/auth/me")
      .then((user) => enterApp(user))
      .catch(() => logout());
  }
})();
