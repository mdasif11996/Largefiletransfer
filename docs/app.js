(() => {
  const $ = (id) => document.getElementById(id);

  let apiBase = localStorage.getItem("gtransfer_api_base") || "";
  let serverOnline = false;

  const humanSize = (bytes) => {
    let val = Number(bytes || 0);
    const units = ["B", "KB", "MB", "GB", "TB"];
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx++;
    }
    return idx === 0 ? `${val} B` : `${val.toFixed(2)} ${units[idx]}`;
  };

  const escapeHtml = (str) =>
    String(str ?? "").replace(/[&<>"']/g, (m) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[m]));

  const apiUrl = (path) => `${apiBase.replace(/\/+$/, "")}${path}`;

  // Tabs
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function switchTab(name) {
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
  }

  // Connection detection
  async function checkHealth() {
    const badge = $("connectionBadge");
    const text = $("connectionText");
    try {
      const res = await fetch(apiUrl("/api/health"));
      if (res.ok) {
        const data = await res.json();
        serverOnline = true;
        badge.classList.add("online");
        badge.classList.remove("static");
        text.textContent = `Server Connected (v${data.version})`;
        await loadConfig();
        return;
      }
    } catch (_) {
      // Static GitHub Pages / standalone fallback
    }
    serverOnline = false;
    badge.classList.remove("online");
    badge.classList.add("static");
    text.textContent = "Static Web Link Mode (Git Raw / Browser Crypto)";
  }

  // Dropzone UI
  const dropzone = $("dropzone");
  const sendFile = $("sendFile");
  sendFile.addEventListener("change", () => {
    if (sendFile.files.length > 0) {
      const f = sendFile.files[0];
      $("selectedFileName").textContent = f.name;
      $("selectedFileMeta").textContent = `${humanSize(f.size)} — ready to split & transfer`;
    }
  });
  ["dragenter", "dragover"].forEach((ev) =>
    dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.add("dragover"); })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dropzone.addEventListener(ev, (e) => { e.preventDefault(); dropzone.classList.remove("dragover"); })
  );
  dropzone.addEventListener("drop", (e) => {
    if (e.dataTransfer.files.length > 0) {
      sendFile.files = e.dataTransfer.files;
      sendFile.dispatchEvent(new Event("change"));
    }
  });

  $("sendMode").addEventListener("change", () => {
    const mode = $("sendMode").value;
    $("gitSendOptions").classList.toggle("hidden", mode !== "git");
    $("draftsToggleWrap").classList.toggle("hidden", mode === "git");
  });

  // Poll job helper
  async function pollJob(jobId, prefix) {
    const pBox = $(`${prefix}ProgressBox`);
    const pBar = $(`${prefix}ProgressBar`);
    const stageLbl = $(`${prefix}StageLabel`);
    const pctLbl = $(`${prefix}PercentLabel`);
    const msgLbl = $(`${prefix}MessageLabel`);

    pBox.classList.remove("hidden");
    while (true) {
      const res = await fetch(apiUrl(`/api/jobs/${jobId}`));
      if (!res.ok) throw new Error("Failed to check job status.");
      const job = await res.json();
      const pct = Math.min(100, Math.round((job.done / Math.max(job.total, 1)) * 100));
      pBar.style.width = `${pct}%`;
      pctLbl.textContent = `${pct}%`;
      stageLbl.textContent = job.stage.toUpperCase();
      msgLbl.textContent = job.message || "";

      if (job.status === "completed") return job;
      if (job.status === "error") throw new Error(job.error || job.message || "Job failed");
      await new Promise((r) => setTimeout(r, 700));
    }
  }

  // Send Form
  $("sendForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!serverOnline) {
      showResult("sendResultBox", "Sending multi-part emails/Git pushes requires a running GTransfer backend server. Run `gtransfer serve` and set its URL in Settings.", true);
      return;
    }
    const file = sendFile.files[0];
    if (!file) return;

    const btn = $("sendBtn");
    btn.disabled = true;
    $("sendResultBox").classList.add("hidden");

    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("mode", $("sendMode").value);
      fd.append("recipient", $("sendRecipient").value.trim());
      fd.append("password", $("sendPassword").value);
      fd.append("compress", $("sendCompress").checked ? "true" : "false");
      fd.append("chunk_size_mb", $("sendChunkMb").value);
      fd.append("note", $("sendNote").value.trim());
      fd.append("drafts_only", $("sendDrafts").checked ? "true" : "false");
      fd.append("git_repo", $("sendGitRepo").value.trim());
      fd.append("public_web_url", $("sendPublicWebUrl").value.trim());

      const res = await fetch(apiUrl("/api/transfers/send"), { method: "POST", body: fd });
      if (!res.ok) throw new Error((await res.json()).detail || "Upload failed");
      const { job_id } = await res.json();

      const doneJob = await pollJob(job_id, "send");
      const m = doneJob.manifest;
      const webLinkHtml = m.web_link
        ? `<p><strong>Shareable Web Link:</strong> <a href="${escapeHtml(m.web_link)}" target="_blank" style="color:#60a5fa">${escapeHtml(m.web_link)}</a></p>`
        : "";
      const gitHtml = m.git_repo
        ? `<p><strong>Git Branch:</strong> <code>${escapeHtml(m.git_repo)}</code> (${escapeHtml(m.git_branch)})</p>`
        : "";

      showResult(
        "sendResultBox",
        `<strong>Transfer Complete!</strong>
         <p><strong>Transfer ID:</strong> <code>${escapeHtml(m.transfer_id)}</code></p>
         <p><strong>File:</strong> ${escapeHtml(m.original_filename)} (${humanSize(m.total_size)}, ${m.total_chunks} parts)</p>
         <p><strong>SHA-256:</strong> <code>${escapeHtml(m.file_sha256)}</code></p>
         ${webLinkHtml}${gitHtml}
         <p><strong>CLI Receive:</strong> <code>gtransfer receive ${escapeHtml(m.transfer_id)}</code></p>`,
        false
      );
    } catch (err) {
      showResult("sendResultBox", `Error: ${escapeHtml(err.message)}`, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Receive Form (Server Mode OR Browser-Side Public Git Web Link Mode!)
  $("receiveForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const ref = $("receiveRef").value.trim();
    const mode = $("receiveMode").value;
    const password = $("receivePassword").value;
    const gitRepo = $("receiveGitRepo").value.trim();

    if (!ref) return;
    const btn = $("receiveBtn");
    btn.disabled = true;
    $("receiveResultBox").classList.add("hidden");

    try {
      if (serverOnline) {
        const res = await fetch(apiUrl("/api/transfers/receive"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            transfer_ref: ref,
            mode,
            password: password || null,
            git_repo: gitRepo || null,
          }),
        });
        if (!res.ok) throw new Error((await res.json()).detail || "Failed to start receive job");
        const { job_id } = await res.json();
        const doneJob = await pollJob(job_id, "receive");
        const m = doneJob.manifest;
        const dlUrl = apiUrl(doneJob.download_url);
        showResult(
          "receiveResultBox",
          `<strong>Verified &amp; Reassembled!</strong>
           <p><strong>File:</strong> ${escapeHtml(m.original_filename)} (${humanSize(m.total_size)})</p>
           <p><strong>SHA-256:</strong> <code>${escapeHtml(m.file_sha256)}</code></p>
           <p><a class="btn primary" href="${escapeHtml(dlUrl)}" download="${escapeHtml(m.original_filename)}">Download File</a></p>`,
          false
        );
      } else {
        await receiveFromPublicGitInBrowser(ref, gitRepo, password);
      }
    } catch (err) {
      showResult("receiveResultBox", `Error: ${escapeHtml(err.message)}`, true);
    } finally {
      btn.disabled = false;
    }
  });

  // Pure Browser-side GitHub/GitLab Raw Fetch + WebCrypto AES-256-GCM + SHA-256 Verification
  function parseGitWebSource(ref, repoOverride) {
    let repo = repoOverride || "";
    let branch = "";
    let transferId = ref;

    try {
      if (ref.startsWith("http://") || ref.startsWith("https://")) {
        const u = new URL(ref);
        if (u.searchParams.get("git")) {
          repo = u.searchParams.get("git");
          branch = u.searchParams.get("branch") || "";
          transferId = u.searchParams.get("transfer") || transferId;
        } else {
          const ghMatch = ref.match(/^(https?:\/\/[^/]+\/[^/]+\/[^/]+)\/(?:-\/)?tree\/(.+?)(?:\/transfers\/([^/]+))?\/?$/);
          if (ghMatch) {
            repo = ghMatch[1];
            branch = ghMatch[2];
            transferId = ghMatch[3] || (branch.startsWith("gtransfer/") ? branch.split("/")[1] : "");
          }
        }
      }
    } catch (_) {}

    if (!branch && transferId) branch = `gtransfer/${transferId}`;
    repo = repo.replace(/\.git$/, "").replace(/\/+$/, "");

    let rawBase = "";
    const ghRepoMatch = repo.match(/^https?:\/\/github\.com\/([^/]+)\/([^/]+)$/);
    const glRepoMatch = repo.match(/^https?:\/\/gitlab\.com\/([^/]+)\/([^/]+)$/);
    if (ghRepoMatch) {
      rawBase = `https://raw.githubusercontent.com/${ghRepoMatch[1]}/${ghRepoMatch[2]}/${branch}/transfers/${transferId}`;
    } else if (glRepoMatch) {
      rawBase = `https://gitlab.com/${glRepoMatch[1]}/${glRepoMatch[2]}/-/raw/${branch}/transfers/${transferId}`;
    } else {
      throw new Error("In Static Web Link mode (no backend), provide a public GitHub/GitLab link or connect a backend server in Settings.");
    }
    return { rawBase, transferId };
  }

  async function sha256Hex(buffer) {
    const hash = await crypto.subtle.digest("SHA-256", buffer);
    return Array.from(new Uint8Array(hash)).map((b) => b.toString(16).padStart(2, "0")).join("");
  }

  async function deriveKeyBrowser(password, saltBytes) {
    const enc = new TextEncoder().encode(password);
    const keyMat = await crypto.subtle.importKey("raw", enc, "PBKDF2", false, ["deriveKey"]);
    return crypto.subtle.deriveKey(
      { name: "PBKDF2", salt: saltBytes, iterations: 200000, hash: "SHA-256" },
      keyMat,
      { name: "AES-GCM", length: 256 },
      false,
      ["decrypt"]
    );
  }

  async function gunzipBytes(u8) {
    const ds = new DecompressionStream("gzip");
    const stream = new Blob([u8]).stream().pipeThrough(ds);
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }

  async function receiveFromPublicGitInBrowser(ref, repoOverride, password) {
    const { rawBase } = parseGitWebSource(ref, repoOverride);
    const pBox = $("receiveProgressBox");
    const pBar = $("receiveProgressBar");
    const stageLbl = $("receiveStageLabel");
    const pctLbl = $("receivePercentLabel");
    const msgLbl = $("receiveMessageLabel");
    pBox.classList.remove("hidden");

    stageLbl.textContent = "MANIFEST";
    msgLbl.textContent = `Fetching manifest from ${rawBase}`;
    const manRes = await fetch(`${rawBase}/manifest.json`);
    if (!manRes.ok) throw new Error(`Could not fetch manifest.json (${manRes.status})`);
    const manifest = await manRes.json();

    let aesKey = null;
    if (manifest.encrypted) {
      if (!password) throw new Error("This transfer is encrypted. Please enter the decryption password.");
      const saltBin = Uint8Array.from(atob(manifest.salt_b64), (c) => c.charCodeAt(0));
      aesKey = await deriveKeyBrowser(password, saltBin);
    }

    const parts = [];
    const sorted = [...manifest.chunks].sort((a, b) => a.index - b.index);
    for (let i = 0; i < sorted.length; i++) {
      const c = sorted[i];
      const pct = Math.round(((i + 1) / sorted.length) * 100);
      stageLbl.textContent = "DOWNLOADING";
      pctLbl.textContent = `${pct}%`;
      pBar.style.width = `${pct}%`;
      msgLbl.textContent = `Downloading & verifying part ${i + 1}/${sorted.length}`;

      const cRes = await fetch(`${rawBase}/chunks/${c.filename}`);
      if (!cRes.ok) throw new Error(`Failed to fetch chunk ${c.filename}`);
      let buf = await cRes.arrayBuffer();
      const gotSha = await sha256Hex(buf);
      if (gotSha !== c.sha256) throw new Error(`SHA-256 mismatch on chunk ${c.index}`);

      let u8 = new Uint8Array(buf);
      if (manifest.encrypted) {
        const nonce = u8.slice(0, 12);
        const ciphertext = u8.slice(12);
        const aad = new TextEncoder().encode(`${manifest.transfer_id}:${c.index}`);
        try {
          const dec = await crypto.subtle.decrypt({ name: "AES-GCM", iv: nonce, additionalData: aad }, aesKey, ciphertext);
          u8 = new Uint8Array(dec);
        } catch (_) {
          throw new Error("Decryption failed: wrong password or corrupted chunk.");
        }
      }
      if (manifest.compressed) {
        u8 = await gunzipBytes(u8);
      }
      parts.push(u8);
    }

    const blob = new Blob(parts, { type: "application/octet-stream" });
    const fullSha = await sha256Hex(await blob.arrayBuffer());
    if (fullSha !== manifest.file_sha256) throw new Error("Final file SHA-256 mismatch!");

    const blobUrl = URL.createObjectURL(blob);
    showResult(
      "receiveResultBox",
      `<strong>Verified &amp; Reassembled in Browser!</strong>
       <p><strong>File:</strong> ${escapeHtml(manifest.original_filename)} (${humanSize(manifest.total_size)})</p>
       <p><strong>SHA-256:</strong> <code>${escapeHtml(manifest.file_sha256)}</code></p>
       <p><a class="btn primary" href="${blobUrl}" download="${escapeHtml(manifest.original_filename)}">Save File</a></p>`,
      false
    );
  }

  // Deliveries list
  $("refreshListBtn").addEventListener("click", loadDeliveries);
  async function loadDeliveries() {
    const container = $("deliveriesList");
    if (!serverOnline) {
      container.innerHTML = `<p class="muted">Connect a backend server in Settings to browse Gmail/Git deliveries.</p>`;
      return;
    }
    container.innerHTML = `<p class="muted">Loading transfers...</p>`;
    try {
      const mode = $("browseMode").value;
      const res = await fetch(apiUrl(`/api/transfers?mode=${encodeURIComponent(mode)}`));
      if (!res.ok) throw new Error((await res.json()).detail || "Failed to list transfers");
      const { transfers } = await res.json();
      if (!transfers.length) {
        container.innerHTML = `<p class="muted">No transfers found for ${escapeHtml(mode)}.</p>`;
        return;
      }
      container.innerHTML = transfers
        .map(
          (t) => `
          <div class="delivery-item">
            <div>
              <strong>${escapeHtml(t.filename)}</strong>
              <div class="muted">${humanSize(t.total_size)} &bull; ${t.total_chunks} parts &bull; <code>${escapeHtml(t.transfer_id)}</code> ${t.encrypted ? "&bull; Encrypted" : ""}</div>
            </div>
            <button class="btn secondary pick-transfer" data-id="${escapeHtml(t.transfer_id)}" data-mode="${escapeHtml(t.transport || mode)}" data-git="${escapeHtml(t.git_repo || "")}">Receive</button>
          </div>`
        )
        .join("");

      container.querySelectorAll(".pick-transfer").forEach((b) => {
        b.addEventListener("click", () => {
          $("receiveRef").value = b.dataset.id;
          $("receiveMode").value = b.dataset.mode || "auto";
          $("receiveGitRepo").value = b.dataset.git || "";
          switchTab("receive");
        });
      });
    } catch (err) {
      container.innerHTML = `<p class="muted" style="color:#f87171">${escapeHtml(err.message)}</p>`;
    }
  }

  // Settings
  async function loadConfig() {
    $("apiBaseInput").value = apiBase;
    try {
      const res = await fetch(apiUrl("/api/config"));
      if (!res.ok) return;
      const cfg = await res.json();
      $("cfgEmail").value = cfg.gmail_email || "";
      $("cfgAppPassword").value = cfg.has_app_password ? "********" : "";
      $("cfgGitRepo").value = cfg.git_repo_url || "";
      $("cfgGitToken").value = cfg.has_git_token ? "********" : "";
      $("cfgPublicWebUrl").value = cfg.public_web_url || "";
      $("cfgChunkMb").value = Math.round((cfg.default_chunk_size || 16777216) / (1024 * 1024));
      $("oauthStatusText").textContent = `credentials.json: ${cfg.oauth_credentials_exists ? "Present" : "Missing"} | OAuth Token: ${cfg.oauth_token_exists ? "Authorized" : "Not authorized"}`;
    } catch (_) {}
  }

  $("saveApiBaseBtn").addEventListener("click", async () => {
    apiBase = $("apiBaseInput").value.trim().replace(/\/+$/, "");
    localStorage.setItem("gtransfer_api_base", apiBase);
    await checkHealth();
  });

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!serverOnline) {
      showResult("settingsStatus", "No backend server connected.", true);
      return;
    }
    try {
      const body = {
        gmail_email: $("cfgEmail").value.trim(),
        gmail_app_password: $("cfgAppPassword").value,
        git_repo_url: $("cfgGitRepo").value.trim(),
        git_token: $("cfgGitToken").value,
        public_web_url: $("cfgPublicWebUrl").value.trim(),
        default_chunk_size_mb: Number($("cfgChunkMb").value) || 16,
      };
      const res = await fetch(apiUrl("/api/config"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error((await res.json()).detail || "Save failed");
      showResult("settingsStatus", "Settings saved.", false);
      await loadConfig();
    } catch (err) {
      showResult("settingsStatus", `Error: ${escapeHtml(err.message)}`, true);
    }
  });

  $("oauthCredsFile").addEventListener("change", async () => {
    if (!serverOnline || !$("oauthCredsFile").files.length) return;
    const fd = new FormData();
    fd.append("file", $("oauthCredsFile").files[0]);
    const res = await fetch(apiUrl("/api/auth/oauth/credentials"), { method: "POST", body: fd });
    if (res.ok) {
      showResult("settingsStatus", "Uploaded credentials.json. Now click Authorize Google Account.", false);
      await loadConfig();
    } else {
      showResult("settingsStatus", "Invalid credentials.json file.", true);
    }
  });

  $("oauthAuthorizeBtn").addEventListener("click", async () => {
    if (!serverOnline) return;
    showResult("settingsStatus", "Opening Google OAuth browser consent flow on server...", false);
    try {
      const res = await fetch(apiUrl("/api/auth/oauth/authorize"), { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "OAuth failed");
      showResult("settingsStatus", `Authorized Gmail API for ${escapeHtml(data.email)}`, false);
      await loadConfig();
    } catch (err) {
      showResult("settingsStatus", `OAuth Error: ${escapeHtml(err.message)}`, true);
    }
  });

  function showResult(id, htmlContent, isError) {
    const box = $(id);
    box.innerHTML = htmlContent;
    box.classList.toggle("error", Boolean(isError));
    box.classList.remove("hidden");
  }

  // Handle ?transfer=... or ?git=... query params on load (Shareable Web Link!)
  function handleUrlParams() {
    const params = new URLSearchParams(window.location.search);
    const tid = params.get("transfer");
    const git = params.get("git");
    if (tid || git) {
      $("receiveRef").value = window.location.search.includes("git=") ? window.location.href : (tid || git);
      if (git) {
        $("receiveMode").value = "git";
        $("receiveGitRepo").value = git;
      }
      switchTab("receive");
    }
  }

  handleUrlParams();
  checkHealth();
})();
