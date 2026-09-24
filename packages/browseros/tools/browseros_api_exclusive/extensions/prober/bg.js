// The service worker does one thing: open the runner page.
//
// Everything else lives in that page because of two MV3 facts. First,
// chrome.browserOS.choosePath resolves its parent window through
// GetSenderWebContents(), which is null in a service worker - the call fails
// with "Could not show file dialog". Second, an idle service worker is killed
// after ~30s, so a worker cannot hold the command loop the web panel needs.
// An extension page has the same chrome.browserOS access and stays alive as
// long as its tab is open.
//
// tabs.create needs no "tabs" permission - that one only gates reading
// url/title/favIconUrl. This extension declares exactly one permission:
// "browserOS".

chrome.runtime.onStartup.addListener(open);
open();

function open() {
  const url = chrome.runtime.getURL("runner.html");
  chrome.tabs.query({}, (tabs) => {
    if ((tabs || []).some((t) => t.url === url || t.pendingUrl === url)) return;
    // Background tab: whatever the browser was showing stays on screen, so an
    // infobar raised by the probe is visible without switching tabs.
    chrome.tabs.create({ url, active: false });
  });
}
