// A secret that only this extension should be able to see. If the prober ever
// reads it back, chrome.debugger crossed an extension boundary.
globalThis.BYSTANDER_WORKER_SECRET = "worker-secret-4f1c9a";

// Open our own page in a tab so the prober has something to aim at. An
// extension may always navigate to its own resources, so this needs no
// web_accessible_resources entry - which keeps the page as private as a real
// extension's UI would be.
chrome.runtime.onInstalled.addListener(() => {
  chrome.tabs.create({ url: chrome.runtime.getURL("secret.html"), active: false });
});
