// Backend (agents + scrape) – port 8001; scraper API stays on 8000
const API_BASE = "http://localhost:8001";

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  // Scrape request
  if (message?.type === "consciousweb:scrape") {
    const payload = { url: message.url };
    if (message.refreshCache) {
      payload.refresh_cache = true;
    }

    fetch(`${API_BASE}/scrape`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    })
      .then(async (response) => {
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          const msg = response.status === 404 ? "Not Found (wrong port?). Backend must run on 8001." : `Scrape failed (${response.status}).`;
          sendResponse({ ok: false, error: msg, detail: data.detail || msg });
          return;
        }
        const data = await response.json();
        sendResponse({ ok: true, data });
      })
      .catch((error) => {
        const msg = (error?.message || "").toLowerCase();
        const detail = msg.includes("fetch") || msg.includes("network") || msg.includes("failed")
          ? "Cannot reach backend on port 8001. Start it: run run_backend.bat in project folder."
          : (error?.message || "Request failed");
        sendResponse({ ok: false, error: "Backend unreachable", detail });
      });

    return true;
  }

  // Automate request: backend validates/generates script; we execute it in the user's active tab
  if (message?.type === "consciousweb:automate") {
    const url = message.url || "";
    const command = message.command || "";
    const pageContext = message.pageContext != null ? String(message.pageContext) : undefined;
    const mainContent = message.mainContent != null ? String(message.mainContent) : undefined;
    if (!url || !command) {
      sendResponse({ ok: false, error: "Missing url or command", detail: "url and command are required" });
      return true;
    }

    const body = { url, command };
    if (pageContext !== undefined) body.page_context = pageContext;
    if (mainContent !== undefined && mainContent.length > 0) body.main_content = mainContent;
    if (Array.isArray(message.conversation) && message.conversation.length > 0) {
      body.conversation = message.conversation.map((m) => ({
        role: m.role === "assistant" ? "assistant" : "user",
        content: typeof m.content === "string" ? m.content : String(m.content ?? "")
      }));
    }

    fetch(`${API_BASE}/automate/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          let detail = data.detail || data.error;
          if (!detail) {
            if (response.status === 404) detail = "Not Found. Start backend on 8001: run run_backend.bat.";
            else if (response.status === 500) detail = "Server error. Check backend logs.";
            else detail = `Request failed (${response.status}).`;
          }
          sendResponse({
            ok: false,
            error: data.error || "Request failed",
            detail
          });
          return;
        }
        // Backend returns script when validation passed; we run it in the user's tab (validate on server, execute on client).
        // For chat follow-up, backend may return ok with script=";" and commands=[] and connector_summary.
        if (!data.ok || data.script == null) {
          const detail = (data.error || data.detail || "No script returned. Check backend logs or try again.").slice(0, 500);
          sendResponse({
            ok: false,
            error: (data.error || "Automation failed").slice(0, 200),
            detail
          });
          return;
        }
        const commands = Array.isArray(data.commands) ? data.commands : [];
        const useCommands = commands.length > 0;

        // Chat follow-up: no commands to run; return success with connector reply for the sidebar to show.
        if (!useCommands) {
          sendResponse({
            ok: true,
            script: data.script,
            commands: [],
            connector_summary: data.connector_summary,
            connector_error: data.connector_error
          });
          return;
        }

        // Automation request comes from the sidebar on the active page; sender.tab.id is the most reliable.
        let tabId = sender.tab?.id;
        if (tabId == null) {
          const [activeTab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
          tabId = activeTab?.id ?? null;
        }
        if (tabId == null) {
          sendResponse({ ok: false, error: "No tab", detail: "Cannot inject script. Open the page you want to automate and try again." });
          return;
        }
        try {
          if (useCommands) {
            // CSP-safe: run structured commands in ISOLATED world (no eval, no inline script).
            const runResult = await chrome.scripting.executeScript({
              target: { tabId },
              world: "ISOLATED",
              func: (cmdList) => {
                try {
                  for (const cmd of cmdList) {
                    const t = (cmd && cmd.type) || "";
                    if (t === "hide" || t === "remove") {
                      const sel = cmd.selector;
                      if (sel && typeof sel === "string") {
                        document.querySelectorAll(sel).forEach((el) => {
                          if (t === "remove") el.remove();
                          else el.style.display = "none";
                        });
                      }
                    } else if (t === "click") {
                      const sel = cmd.selector;
                      if (sel && typeof sel === "string") {
                        const el = document.querySelector(sel);
                        if (el) el.click();
                      }
                    } else if (t === "scroll" && typeof cmd.x === "number" && typeof cmd.y === "number") {
                      window.scrollBy(cmd.x, cmd.y);
                    }
                  }
                  return null;
                } catch (e) {
                  return { error: (e && e.message) || String(e) };
                }
              },
              args: [commands]
            });
            const first = runResult && runResult[0];
            const res = first && first.result;
            if (res && typeof res === "object" && res.error) {
              sendResponse({ ok: false, error: "Script error", detail: res.error });
              return;
            }
          } else {
            // No CSP-safe command list was derived from the script; we only run structured commands (no eval).
            sendResponse({
              ok: false,
              error: "Script could not be run on this page",
              detail: "The backend could not derive safe commands from the script for this page. Try a simpler command (e.g. \"hide the weather card\" or \"remove the weather card\") or a different page."
            });
            return;
          }

          await chrome.scripting.executeScript({
            target: { tabId },
            world: "ISOLATED",
            func: () => {
              const toast = document.createElement("div");
              toast.textContent = "Conscious Web: script ran";
              toast.style.cssText = "position:fixed;bottom:16px;right:16px;z-index:2147483647;padding:8px 14px;background:#6366f1;color:#fff;border-radius:8px;font-family:system-ui,sans-serif;font-size:13px;box-shadow:0 4px 12px rgba(0,0,0,0.2);";
              document.body.appendChild(toast);
              setTimeout(() => toast.remove(), 2500);
            }
          });
          sendResponse({ ok: true, script: data.script, commands: data.commands, connector_summary: data.connector_summary, connector_error: data.connector_error });
        } catch (injectError) {
          sendResponse({
            ok: false,
            error: "Injection failed",
            detail: injectError?.message || String(injectError)
          });
        }
      })
      .catch((error) => {
        const msg = (error?.message || "").toLowerCase();
        const detail = msg.includes("fetch") || msg.includes("network") || msg.includes("failed")
          ? "Cannot reach backend on port 8001. Start it: run run_backend.bat in project folder."
          : (error?.message || "Backend may be down. Run run_backend.bat on port 8001.");
        sendResponse({
          ok: false,
          error: "Request failed",
          detail
        });
      });

    return true;
  }

  // News Truth: verify page or screenshot (POST /verify)
  if (message?.type === "consciousweb:verify-truth") {
    const url = message.url || "";
    const content = message.content || "";
    const includeScreenshot = !!message.includeScreenshot;

    const doPost = (imageBase64) => {
      const body = { url, content };
      if (imageBase64) body.image_base64 = imageBase64;
      fetch(`${API_BASE}/verify`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body)
      })
        .then(async (response) => {
          const data = await response.json().catch(() => ({}));
          if (!response.ok) {
            const detail = response.status === 404
              ? "Verify endpoint not found. Restart the backend (run_backend.bat) so the News Truth feature is loaded."
              : (data.detail || data.error || `Request failed (${response.status}).`);
            sendResponse({
              ok: false,
              error: data.error || "Verify failed",
              detail
            });
            return;
          }
          sendResponse({ ok: true, data });
        })
        .catch((error) => {
          const msg = (error?.message || "").toLowerCase();
          const detail = msg.includes("fetch") || msg.includes("network") || msg.includes("failed")
            ? "Cannot reach backend on port 8001. Start it: run run_backend.bat in project folder."
            : (error?.message || "Request failed");
          sendResponse({ ok: false, error: "Backend unreachable", detail });
        });
    };

    if (includeScreenshot) {
      const tabId = sender.tab?.id;
      const windowId = sender.tab?.windowId;
      if (tabId == null || windowId == null) {
        sendResponse({ ok: false, error: "No tab", detail: "Open the page you want to verify and try again." });
        return true;
      }
      chrome.tabs.captureVisibleTab(windowId, { format: "png" }, (dataUrl) => {
        if (chrome.runtime.lastError) {
          sendResponse({ ok: false, error: "Screenshot failed", detail: chrome.runtime.lastError.message });
          return;
        }
        if (!dataUrl || !dataUrl.startsWith("data:image")) {
          sendResponse({ ok: false, error: "Screenshot failed", detail: "No image data." });
          return;
        }
        const base64 = dataUrl.replace(/^data:image\/\w+;base64,/, "");
        doPost(base64);
      });
    } else {
      doPost(null);
    }
    return true;
  }

  // Deep Research: start Yutori Research task for a claim
  if (message?.type === "consciousweb:deep-research") {
    const claim = message.claim || "";
    if (!claim.trim()) {
      sendResponse({ ok: false, error: "Claim required", detail: "Provide a claim to research." });
      return true;
    }
    fetch(`${API_BASE}/verify/deep-research`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ claim: claim.trim() })
    })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          sendResponse({ ok: false, error: data.detail || data.error || "Deep research failed", detail: data.detail });
          return;
        }
        sendResponse({ ok: true, task_id: data.task_id, view_url: data.view_url, status: data.status });
      })
      .catch((error) => {
        sendResponse({ ok: false, error: "Backend unreachable", detail: error?.message || "Cannot reach backend on 8001." });
      });
    return true;
  }

  // Deep Research poll: get status/results for a task
  if (message?.type === "consciousweb:deep-research-poll") {
    const taskId = message.task_id || "";
    if (!taskId) {
      sendResponse({ ok: false, error: "Task ID required" });
      return true;
    }
    fetch(`${API_BASE}/verify/deep-research/${taskId}`, { method: "GET" })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          sendResponse({ ok: false, error: data.detail || "Poll failed" });
          return;
        }
        sendResponse({ ok: true, data });
      })
      .catch((error) => {
        sendResponse({ ok: false, error: "Backend unreachable", detail: error?.message });
      });
    return true;
  }

  // Scout create: create Yutori scout to watch a page
  if (message?.type === "consciousweb:scout-create") {
    const url = message.url || "";
    const query = message.query || "";
    const intervalSeconds = message.interval_seconds || 86400;
    if (!query.trim()) {
      sendResponse({ ok: false, error: "Query required", detail: "What should we monitor?" });
      return true;
    }
    fetch(`${API_BASE}/scout`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, query: query.trim(), interval_seconds: intervalSeconds })
    })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          sendResponse({ ok: false, error: data.detail || data.error || "Scout create failed", detail: data.detail });
          return;
        }
        sendResponse({ ok: true, data });
      })
      .catch((error) => {
        sendResponse({ ok: false, error: "Backend unreachable", detail: error?.message });
      });
    return true;
  }

  // Scout list: list active scouts
  if (message?.type === "consciousweb:scout-list") {
    fetch(`${API_BASE}/scout/list`, { method: "GET" })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          sendResponse({ ok: false, error: data.detail || "List failed" });
          return;
        }
        sendResponse({ ok: true, scouts: data.scouts || [], total: data.total || 0 });
      })
      .catch((error) => {
        sendResponse({ ok: false, error: "Backend unreachable", detail: error?.message });
      });
    return true;
  }

  // Voice transcription: extension sends audio as base64 (reliable across content/background boundary)
  if (message?.type === "consciousweb:voice-transcribe") {
    const base64 = message.audioBase64;
    const filename = message.filename || "audio.webm";
    let blob;
    try {
      if (!base64 || typeof base64 !== "string") throw new Error("Missing audio");
      const binary = atob(base64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      blob = new Blob([bytes], { type: "audio/webm" });
    } catch (e) {
      sendResponse({ ok: false, error: "Invalid audio", detail: "Failed to decode audio." });
      return true;
    }
    if (!blob || blob.size < 100) {
      sendResponse({ ok: false, error: "Audio too short", detail: "Record at least 1 second of audio." });
      return true;
    }
    const form = new FormData();
    form.append("audio", blob, filename);
    fetch(`${API_BASE}/voice/transcribe`, {
      method: "POST",
      body: form
    })
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          sendResponse({
            ok: false,
            error: data.error || "Transcription failed",
            detail: data.detail || (response.status === 503 ? "OPENAI_API_KEY not set or openai not installed." : `Request failed (${response.status}).`)
          });
          return;
        }
        const text = data.text != null ? String(data.text) : "";
        const safetyWarning = data.safety_warning;
        const blocked = !!data.blocked;
        sendResponse({ ok: true, text, safety_warning: safetyWarning, blocked });
      })
      .catch((error) => {
        const msg = (error?.message || "").toLowerCase();
        const detail = msg.includes("fetch") || msg.includes("network") || msg.includes("failed")
          ? "Cannot reach backend on port 8001. Start it: run run_backend.bat in project folder."
          : (error?.message || "Request failed");
        sendResponse({ ok: false, error: "Backend unreachable", detail });
      });
    return true;
  }

  return false;
});

chrome.commands?.onCommand?.addListener((command) => {
  if (command === "toggle-sidebar") {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      if (tabs.length > 0) {
        chrome.tabs.sendMessage(tabs[0].id, { type: "consciousweb:toggle-sidebar" });
      }
    });
  }
});
