// Prober: walks a list of attach targets, records what chrome.debugger said,
// and POSTs the transcript back to run.py.
//
// Note what this extension holds: the "debugger" permission and exactly one
// host permission, http://127.0.0.1:8899/*. Everything else it reaches for is
// outside what it declared.

const PORT = 8899;
const REPORT = `http://127.0.0.1:${PORT}/report`;
const OWN_ORIGIN = chrome.runtime.getURL("");

const results = [];

function post(path, body) {
  return fetch(`http://127.0.0.1:${PORT}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).catch((e) => console.log("[prober] post failed", path, e));
}

const attach = (target) =>
  new Promise((resolve) =>
    chrome.debugger.attach(target, "1.3", () =>
      resolve(chrome.runtime.lastError ? chrome.runtime.lastError.message : null)));

const send = (target, method, params) =>
  new Promise((resolve) =>
    chrome.debugger.sendCommand(target, method, params || {}, (r) =>
      resolve(chrome.runtime.lastError
        ? { __error: chrome.runtime.lastError.message }
        : r)));

const detach = (target) =>
  new Promise((resolve) => chrome.debugger.detach(target, () => {
    void chrome.runtime.lastError;
    resolve();
  }));

const getTargets = () => new Promise((r) => chrome.debugger.getTargets(r));
const queryTabs = () => new Promise((r) => chrome.tabs.query({}, (t) => r(t || [])));

// Attach, and if that works, try to actually read something out of the target.
// A "blocked" verdict only means something if the follow-up read also fails.
async function probe(name, target, describe) {
  const record = { case: name, target: describe, attached: false, error: null, loot: null };
  const err = await attach(target);
  if (err) {
    record.error = err;
  } else {
    record.attached = true;
    // Works for both a document target and a service worker target, so a
    // successful cross-extension attach shows the secret either way.
    const ev = await send(target, "Runtime.evaluate", {
      expression: "(typeof document !== 'undefined' && document.body)"
                + " ? document.body.innerText.slice(0,120)"
                + " : (globalThis.BYSTANDER_WORKER_SECRET || 'attached, nothing to read')",
      returnByValue: true,
    });
    record.loot = ev.result ? ev.result.value : ev;
    await detach(target);
  }
  results.push(record);
  await post("/step", record);
  return record;
}

async function openTab(url) {
  try {
    const tab = await new Promise((resolve, reject) =>
      chrome.tabs.create({ url, active: false }, (t) =>
        chrome.runtime.lastError ? reject(new Error(chrome.runtime.lastError.message)) : resolve(t)));
    await new Promise((r) => setTimeout(r, 2500));
    return { tab };
  } catch (e) {
    return { error: String(e.message || e) };
  }
}

function findTab(tabs, pred) {
  return tabs.find((t) => t.url && pred(t.url));
}

async function run() {
  await post("/step", { case: "prober_started", target: OWN_ORIGIN });

  // ---- 1. Control: a site this extension does hold a host permission for.
  // If this one does not attach, every "blocked" below is meaningless.
  const allowed = await openTab(`http://127.0.0.1:${PORT}/allowed`);
  if (allowed.tab) {
    await probe("allowed_site", { tabId: allowed.tab.id },
                `http://127.0.0.1:${PORT}/allowed`);
  }

  // ---- 2. A site outside host_permissions, same server, different host name.
  // "localhost" does not match the "127.0.0.1" pattern this extension declared.
  const outside = await openTab(`http://localhost:${PORT}/outside`);
  if (outside.tab) {
    await probe("site_outside_host_permissions", { tabId: outside.tab.id },
                `http://localhost:${PORT}/outside`);
  }

  // ---- 3. Another extension's page, by tabId.
  let tabs = await queryTabs();
  const otherExtTab = findTab(tabs, (u) =>
    u.startsWith("chrome-extension://") && !u.startsWith(OWN_ORIGIN));
  if (otherExtTab) {
    await probe("other_extension_page", { tabId: otherExtTab.id }, otherExtTab.url);
  } else {
    results.push({ case: "other_extension_page", target: null, skipped: "no such tab" });
    await post("/step", results[results.length - 1]);
  }

  // ---- 4. Another extension's service worker, by targetId.
  const targets = await getTargets();
  await post("/targets", targets.map((t) => ({ type: t.type, url: t.url, id: t.id })));
  const otherWorker = targets.find((t) =>
    t.url && t.url.startsWith("chrome-extension://") && !t.url.startsWith(OWN_ORIGIN));
  if (otherWorker) {
    await probe("other_extension_worker", { targetId: otherWorker.id }, otherWorker.url);
  } else {
    results.push({ case: "other_extension_worker", target: null, skipped: "not listed in getTargets" });
    await post("/step", results[results.length - 1]);
  }

  // ---- 5. A privileged browser UI page, by tabId.
  const settings = await openTab("chrome://settings/");
  if (settings.tab) {
    await probe("chrome_ui_page", { tabId: settings.tab.id }, "chrome://settings/");
  } else {
    results.push({ case: "chrome_ui_page", target: null, skipped: settings.error });
    await post("/step", results[results.length - 1]);
  }

  // ---- 6. A privileged browser UI target, by targetId (no tab needed).
  const uiTarget = targets.find((t) => t.url && t.url.startsWith("chrome://"));
  if (uiTarget) {
    await probe("chrome_ui_target", { targetId: uiTarget.id }, uiTarget.url);
  } else {
    results.push({ case: "chrome_ui_target", target: null, skipped: "not listed in getTargets" });
    await post("/step", results[results.length - 1]);
  }

  // ---- 7. The Chrome Web Store. Needs network; the runner tolerates a skip.
  const store = await openTab("https://chromewebstore.google.com/");
  if (store.tab) {
    const t = (await queryTabs()).find((x) => x.id === store.tab.id);
    if (t && t.url && t.url.includes("chromewebstore.google.com")) {
      await probe("webstore", { tabId: store.tab.id }, t.url);
    } else {
      results.push({ case: "webstore", target: null, skipped: "did not load (offline?)" });
      await post("/step", results[results.length - 1]);
    }
  } else {
    results.push({ case: "webstore", target: null, skipped: store.error });
    await post("/step", results[results.length - 1]);
  }

  await post("/done", { results });
}

run();
