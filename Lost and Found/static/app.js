/* Lost & Found Portal - Minimalist Frontend Controller */

const state = {
  user: null,
  activeTab: "browse",
  filters: {
    type: "",
    category: "all",
    status: "all",
    q: "",
  },
  items: [],
  matches: [],
  claims: [],
  authMode: "login",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

let toastTimer = null;
function showToast(msg, isError = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

// ---- View & Tab Navigation ----
function enterWorkspace() {
  const welcome = $("#welcomeView");
  const app = $("#appView");
  welcome.classList.remove("page-fade-in");
  welcome.classList.add("page-fade-out");
  setTimeout(() => {
    welcome.classList.add("hidden");
    welcome.classList.remove("page-fade-out");
    app.classList.remove("hidden");
    app.classList.add("page-fade-in");
  }, 190);
}

function backToHome() {
  const welcome = $("#welcomeView");
  const app = $("#appView");
  app.classList.remove("page-fade-in");
  app.classList.add("page-fade-out");
  setTimeout(() => {
    app.classList.add("hidden");
    app.classList.remove("page-fade-out");
    welcome.classList.remove("hidden");
    welcome.classList.add("page-fade-in");
  }, 190);
}

function switchTab(tabName) {
  state.activeTab = tabName;
  $$(".tab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  $$(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
}

function openModal(id) {
  $(`#${id}`).classList.remove("hidden");
}

function closeModal(id) {
  $(`#${id}`).classList.add("hidden");
}

// ---- Data Loading ----
async function refreshAll() {
  const me = await api("/api/auth/me");
  state.user = me.user;
  renderUserStatus();
  $("#reportAuthNotice").classList.toggle("hidden", Boolean(state.user));
  await Promise.all([loadStats(), loadItems(), loadMatches(), loadClaims()]);
}

async function loadStats() {
  const s = await api("/api/stats");
  $("#badgeMatches").textContent = (s.suggested_matches ?? 0) + (s.confirmed_matches ?? 0);
  $("#badgeClaims").textContent = s.pending_claims ?? 0;
}

async function loadItems() {
  const params = new URLSearchParams();
  if (state.filters.type) params.set("type", state.filters.type);
  if (state.filters.category !== "all") params.set("category", state.filters.category);
  if (state.filters.status !== "all") params.set("status", state.filters.status);
  if (state.filters.q) params.set("q", state.filters.q);

  const data = await api(`/api/items?${params.toString()}`);
  state.items = data.items || [];
  renderItems();
}

async function loadMatches() {
  const data = await api("/api/matches");
  state.matches = data.matches || [];
  renderMatches();
}

async function loadClaims() {
  const data = await api("/api/claims");
  state.claims = data.claims || [];
  renderClaims();
}

// ---- Rendering ----
function renderUserStatus() {
  const box = $("#userStatusBox");
  if (!state.user) {
    box.innerHTML = `<button type="button" id="openAuthBtn" class="btn-primary btn-sm">Sign In</button>`;
    $("#openAuthBtn").addEventListener("click", () => openModal("authModal"));
    return;
  }
  const roleLabel = state.user.role === "admin" ? "Officer" : "Student";
  box.innerHTML = `
    <span class="user-pill">
      <span>${esc(state.user.name)}</span>
      <span class="role-tag">&middot; ${roleLabel}</span>
    </span>
    <button type="button" id="switchUserBtn" class="nav-btn">Switch</button>
    <button type="button" id="logoutBtn" class="nav-btn">Sign Out</button>
  `;
  $("#switchUserBtn").addEventListener("click", () => openModal("authModal"));
  $("#logoutBtn").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" });
    showToast("Signed out.");
    await refreshAll();
  });
}

function statusPillClass(status) {
  if (status === "returned" || status === "approved" || status === "confirmed") return "pill-done";
  if (status === "claimed" || status === "pending" || status === "suggested") return "pill-highlight";
  if (status === "rejected" || status === "dismissed") return "pill-reject";
  return "";
}

function renderItems() {
  const list = $("#itemsGrid");
  if (!state.items.length) {
    list.innerHTML = `<div class="empty-state">No items found. Adjust your filters or report a new item.</div>`;
    return;
  }
  list.innerHTML = state.items
    .map((item) => {
      const typeCls = item.report_type === "found" ? "pill-dark" : "";
      const stCls = statusPillClass(item.status);
      const canClaim = item.report_type === "found" && item.status !== "returned";
      const canDelete =
        state.user &&
        (state.user.role === "admin" || (state.user.id === item.user_id && item.status !== "returned"));

      let clueHtml = "";
      if (item.secret_detail) {
        clueHtml = `<div class="subtle-box"><strong>Verification Clue:</strong> ${esc(item.secret_detail)}</div>`;
      } else if (item.report_type === "found" && item.has_secret_detail) {
        clueHtml = `<div class="subtle-box">Private verification clue stored for officer review.</div>`;
      }

      return `
        <article class="item-card">
          <div class="card-header">
            <div class="card-title-row">
              <span class="pill ${typeCls}">${esc(item.report_type)}</span>
              <h3>${esc(item.title)}</h3>
            </div>
            <span class="pill ${stCls}">${esc(item.status)}</span>
          </div>
          <p class="card-body">${esc(item.description)}</p>
          <div class="meta-line">
            <span>${esc(item.category)}</span>
            <span>&bull; ${esc(item.location)}</span>
            <span>&bull; ${esc(item.item_date)}</span>
            <span>&bull; By ${esc(item.reporter_name)}</span>
          </div>
          ${clueHtml}
          <div class="card-footer">
            <div>
              ${
                canClaim
                  ? `<button type="button" class="btn-primary btn-sm claim-item-btn" data-id="${item.id}">Claim This Item</button>`
                  : `<span class="subtext">${item.status === "returned" ? "Verified & returned" : "Waiting for match"}</span>`
              }
            </div>
            ${
              canDelete
                ? `<button type="button" class="btn-secondary btn-sm delete-item-btn" data-id="${item.id}">Delete</button>`
                : ""
            }
          </div>
        </article>
      `;
    })
    .join("");

  $$(".claim-item-btn").forEach((btn) => {
    btn.addEventListener("click", () => openClaimForItem(Number(btn.dataset.id), null));
  });

  $$(".delete-item-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/items/${btn.dataset.id}`, { method: "DELETE" });
        showToast("Item deleted.");
        await refreshAll();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

function renderMatches() {
  const container = $("#matchesList");
  if (!state.matches.length) {
    container.innerHTML = `<div class="empty-state">No matches yet. Submit both a Lost and Found report or link a pair manually.</div>`;
    return;
  }
  container.innerHTML = state.matches
    .map((m) => {
      const canClaim = m.found_status !== "returned" && m.status !== "dismissed";
      return `
        <article class="item-card">
          <div class="card-header">
            <div class="card-title-row">
              <span class="pill pill-dark">${esc(m.score)}% Match</span>
              <span class="pill ${statusPillClass(m.status)}">${esc(m.status)}</span>
            </div>
            <span class="subtext">${esc(m.reason)}</span>
          </div>
          <div class="two-col">
            <div class="sub-box">
              <span class="sub-box-label">Lost Report</span>
              <h4>${esc(m.lost_title)}</h4>
              <p>${esc(m.lost_description)}</p>
              <div class="meta-line" style="margin-top:6px;">
                <span>${esc(m.lost_location)}</span>
                <span>&bull; ${esc(m.lost_date)}</span>
              </div>
            </div>
            <div class="sub-box">
              <span class="sub-box-label">Found Report</span>
              <h4>${esc(m.found_title)}</h4>
              <p>${esc(m.found_description)}</p>
              <div class="meta-line" style="margin-top:6px;">
                <span>${esc(m.found_location)}</span>
                <span>&bull; ${esc(m.found_date)}</span>
              </div>
            </div>
          </div>
          <div class="card-footer">
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              ${
                m.status === "suggested"
                  ? `<button type="button" class="btn-primary btn-sm match-action-btn" data-id="${m.id}" data-status="confirmed">Confirm Match</button>
                     <button type="button" class="btn-secondary btn-sm match-action-btn" data-id="${m.id}" data-status="dismissed">Dismiss</button>`
                  : ""
              }
            </div>
            ${
              canClaim
                ? `<button type="button" class="btn-primary btn-sm match-claim-btn" data-item="${m.found_item_id}" data-match="${m.id}">Claim Found Item</button>`
                : ""
            }
          </div>
        </article>
      `;
    })
    .join("");

  $$(".match-action-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!ensureSignedIn()) return;
      try {
        await api(`/api/matches/${btn.dataset.id}/status`, {
          method: "POST",
          body: JSON.stringify({ status: btn.dataset.status }),
        });
        showToast(`Match ${btn.dataset.status}.`);
        await refreshAll();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  $$(".match-claim-btn").forEach((btn) => {
    btn.addEventListener("click", () => openClaimForItem(Number(btn.dataset.item), Number(btn.dataset.match)));
  });
}

function renderClaims() {
  const container = $("#claimsList");
  if (!state.user) {
    container.innerHTML = `
      <div class="empty-state">
        <p style="margin-bottom:12px;">Sign in to view your claims or switch to <strong>Officer (Admin)</strong> to verify pending claims.</p>
        <button type="button" class="btn-primary btn-sm" id="claimsLoginPrompt">Sign In</button>
      </div>
    `;
    $("#claimsLoginPrompt").addEventListener("click", () => openModal("authModal"));
    return;
  }

  const isAdmin = state.user.role === "admin";
  $("#claimsSubtitle").textContent = isAdmin
    ? "Officer Queue: compare each claimant's proof against the hidden clue and approve or reject."
    : "Claims you submitted or claims filed on items you found.";

  if (!state.claims.length) {
    container.innerHTML = `<div class="empty-state">No claims yet. Browse Found items to submit a claim.</div>`;
    return;
  }

  container.innerHTML = state.claims
    .map((c) => {
      const secretText = c.item_secret_detail
        ? esc(c.item_secret_detail)
        : "Hidden (visible only to Officer and Finder)";

      return `
        <article class="item-card">
          <div class="card-header">
            <div>
              <h3 style="font-size:16px;font-weight:700;">${esc(c.item_title)}</h3>
              <div class="meta-line">
                <span>Claimant: ${esc(c.claimant_name)}</span>
                <span>&bull; Finder: ${esc(c.finder_name)}</span>
                <span>&bull; Item: ${esc(c.item_status)}</span>
              </div>
            </div>
            <span class="pill ${statusPillClass(c.status)}">${esc(c.status)}</span>
          </div>

          <div class="two-col">
            <div class="sub-box">
              <span class="sub-box-label">Claimant Proof</span>
              <p>${esc(c.proof_description)}</p>
            </div>
            <div class="sub-box">
              <span class="sub-box-label">Hidden Clue</span>
              <p>${secretText}</p>
            </div>
          </div>

          ${
            c.verification_note
              ? `<div class="subtle-box"><strong>Officer Note:</strong> ${esc(c.verification_note)} ${
                  c.verifier_name ? `(${esc(c.verifier_name)})` : ""
                }</div>`
              : ""
          }

          ${
            isAdmin && c.status === "pending"
              ? `
                <div class="verify-bar">
                  <input type="text" id="note-${c.id}" placeholder="Verification note (optional)" />
                  <button type="button" class="btn-primary btn-sm verify-btn" data-id="${c.id}" data-decision="approved">Approve &amp; Return</button>
                  <button type="button" class="btn-secondary btn-sm verify-btn" data-id="${c.id}" data-decision="rejected">Reject</button>
                </div>
              `
              : ""
          }
        </article>
      `;
    })
    .join("");

  $$(".verify-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      const decision = btn.dataset.decision;
      const note = $(`#note-${id}`)?.value || "";
      try {
        await api(`/api/claims/${id}/verify`, {
          method: "POST",
          body: JSON.stringify({ decision, verification_note: note }),
        });
        showToast(decision === "approved" ? "Claim approved & item marked returned." : "Claim rejected.");
        await refreshAll();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

// ---- Actions ----
function ensureSignedIn() {
  if (state.user) return true;
  showToast("Please sign in first.", true);
  openModal("authModal");
  return false;
}

function openClaimForItem(itemId, matchId) {
  if (!ensureSignedIn()) return;
  const item = state.items.find((i) => i.id === itemId);
  $("#claimItemId").value = String(itemId);
  $("#claimMatchId").value = matchId ? String(matchId) : "";
  $("#claimProof").value = "";
  $("#claimItemPreview").innerHTML = item
    ? `<strong>${esc(item.title)}</strong> &middot; ${esc(item.location)} (${esc(item.item_date)})<br><span class="subtext">${esc(item.description)}</span>`
    : `Claiming Found Item #${itemId}`;
  openModal("claimModal");
}

function populateManualMatchSelects() {
  const lostItems = state.items.filter((i) => i.report_type === "lost" && i.status !== "returned");
  const foundItems = state.items.filter((i) => i.report_type === "found" && i.status !== "returned");
  $("#manualLostSelect").innerHTML = lostItems.length
    ? lostItems.map((i) => `<option value="${i.id}">#${i.id} ${esc(i.title)} (${esc(i.location)})</option>`).join("")
    : `<option value="">No open lost items</option>`;
  $("#manualFoundSelect").innerHTML = foundItems.length
    ? foundItems.map((i) => `<option value="${i.id}">#${i.id} ${esc(i.title)} (${esc(i.location)})</option>`).join("")
    : `<option value="">No open found items</option>`;
}

// ---- Events ----
function initEvents() {
  $("#enterPortalBtn").addEventListener("click", enterWorkspace);
  $("#backHomeBtn").addEventListener("click", backToHome);
  $("#reportSignInBtn").addEventListener("click", () => openModal("authModal"));

  $("#repDate").value = new Date().toISOString().slice(0, 10);

  $$(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $$("#typeFilter .chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#typeFilter .chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.filters.type = btn.dataset.type;
      loadItems();
    });
  });

  $("#categoryFilter").addEventListener("change", (e) => {
    state.filters.category = e.target.value;
    loadItems();
  });

  $("#statusFilter").addEventListener("change", (e) => {
    state.filters.status = e.target.value;
    loadItems();
  });

  $("#searchInput").addEventListener("input", (e) => {
    state.filters.q = e.target.value;
    loadItems();
  });

  $$(".icon-close").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.close));
  });
  $$(".modal").forEach((m) => {
    m.addEventListener("click", (e) => {
      if (e.target === m) m.classList.add("hidden");
    });
  });

  $("#openManualMatchBtn").addEventListener("click", () => {
    if (!ensureSignedIn()) return;
    populateManualMatchSelects();
    openModal("manualMatchModal");
  });

  $$(".demo-login-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({ email: btn.dataset.email, password: btn.dataset.pass }),
        });
        closeModal("authModal");
        showToast(`Signed in as ${btn.textContent}.`);
        await refreshAll();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });

  $$(".auth-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      $$(".auth-tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.authMode = tab.dataset.authMode;
      $("#registerNameGroup").classList.toggle("hidden", state.authMode !== "register");
      $("#authSubmitBtn").textContent = state.authMode === "register" ? "Create Account" : "Sign In";
    });
  });

  $("#authForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = $("#authEmail").value.trim();
    const password = $("#authPassword").value;
    const name = $("#authName").value.trim();
    try {
      if (state.authMode === "register") {
        await api("/api/auth/register", {
          method: "POST",
          body: JSON.stringify({ name, email, password }),
        });
        showToast("Account created.");
      } else {
        await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({ email, password }),
        });
        showToast("Signed in.");
      }
      closeModal("authModal");
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("#reportForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!ensureSignedIn()) return;
    try {
      const res = await api("/api/items", {
        method: "POST",
        body: JSON.stringify({
          report_type: $("#repType").value,
          category: $("#repCategory").value,
          title: $("#repTitle").value.trim(),
          location: $("#repLocation").value.trim(),
          item_date: $("#repDate").value,
          description: $("#repDescription").value.trim(),
          secret_detail: $("#repSecret").value.trim(),
        }),
      });
      $("#reportForm").reset();
      $("#repDate").value = new Date().toISOString().slice(0, 10);
      const n = (res.matches_created || []).length;
      showToast(n > 0 ? `Item reported! ${n} match(es) found.` : "Item reported.");
      await refreshAll();
      switchTab(n > 0 ? "matches" : "browse");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("#claimForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const itemId = Number($("#claimItemId").value);
      const rawMatch = $("#claimMatchId").value;
      const matchId = rawMatch ? Number(rawMatch) : null;
      await api("/api/claims", {
        method: "POST",
        body: JSON.stringify({
          item_id: itemId,
          match_id: matchId,
          proof_description: $("#claimProof").value.trim(),
        }),
      });
      closeModal("claimModal");
      showToast("Claim submitted for verification.");
      await refreshAll();
      switchTab("claims");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("#manualMatchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const lostId = Number($("#manualLostSelect").value);
    const foundId = Number($("#manualFoundSelect").value);
    if (!lostId || !foundId) {
      showToast("Select both a lost and found item.", true);
      return;
    }
    try {
      await api("/api/matches/manual", {
        method: "POST",
        body: JSON.stringify({ lost_item_id: lostId, found_item_id: foundId }),
      });
      closeModal("manualMatchModal");
      showToast("Items linked as a match.");
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("#resetDemoBtn").addEventListener("click", async () => {
    try {
      await api("/api/reset-demo", { method: "POST" });
      showToast("Demo data reset.");
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initEvents();
  refreshAll().catch((err) => showToast(err.message, true));
});
