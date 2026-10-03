const AAVSO_SUBMIT_URL = "https://apps.aavso.org/exosite/submit";
const pending = new Map();

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === "TRANSITBRIDGE_STATUS") {
    chrome.tabs.query({ url: "https://apps.aavso.org/exosite/submit*" }).then((tabs) => {
      sendResponse({ installed: true, aavsoTabOpen: tabs.length > 0 });
    });
    return true;
  }

  if (message?.type === "TRANSITBRIDGE_OPEN_LOGIN") {
    chrome.tabs.create({ url: AAVSO_SUBMIT_URL, active: true });
    sendResponse({ ok: true });
    return false;
  }

  if (message?.type === "TRANSITBRIDGE_SUBMIT") {
    const sourceTabId = sender.tab?.id;
    if (!sourceTabId || !validPayload(message.payload)) {
      sendResponse({ ok: false, error: "Invalid submission request." });
      return false;
    }

    chrome.tabs.create({ url: AAVSO_SUBMIT_URL, active: false }).then((tab) => {
      if (!tab.id) {
        sendResponse({ ok: false, error: "Could not create the AAVSO submission tab." });
        return;
      }
      pending.set(message.payload.jobId, {
        sourceTabId,
        aavsoTabId: tab.id,
        payload: message.payload,
      });
      sendResponse({ ok: true, jobId: message.payload.jobId });
    });
    return true;
  }

  if (message?.type === "TRANSITBRIDGE_AAVSO_READY" && sender.tab?.id) {
    const job = [...pending.values()].find((candidate) => candidate.aavsoTabId === sender.tab.id);
    if (job) {
      chrome.tabs.sendMessage(sender.tab.id, {
        type: "TRANSITBRIDGE_FILL_SUBMISSION",
        payload: job.payload,
      });
    }
    return false;
  }

  if (message?.type === "TRANSITBRIDGE_SUBMISSION_RESULT") {
    const job = pending.get(message.jobId);
    if (!job) return false;
    chrome.tabs.sendMessage(job.sourceTabId, {
      type: "TRANSITBRIDGE_SUBMISSION_RESULT",
      result: message.result,
    });
    if (message.result?.ok) {
      chrome.tabs.remove(job.aavsoTabId).catch(() => undefined);
    } else {
      chrome.tabs.update(job.aavsoTabId, { active: true }).catch(() => undefined);
    }
    pending.delete(message.jobId);
    return false;
  }

  return false;
});

function validPayload(payload) {
  return Boolean(
    payload &&
      typeof payload.jobId === "string" &&
      typeof payload.siteId === "string" &&
      typeof payload.equipmentId === "string" &&
      Array.isArray(payload.files) &&
      payload.files.length >= 2,
  );
}
