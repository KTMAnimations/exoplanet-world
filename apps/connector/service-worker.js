const AAVSO_SUBMIT_URL = "https://apps.aavso.org/exosite/submit";
const PENDING_PREFIX = "pending:";

function pendingKey(jobId) {
  return `${PENDING_PREFIX}${jobId}`;
}

async function savePending(job) {
  await chrome.storage.session.set({ [pendingKey(job.payload.jobId)]: job });
}

async function pendingByJobId(jobId) {
  const key = pendingKey(jobId);
  return (await chrome.storage.session.get(key))[key] ?? null;
}

async function pendingByAavsoTab(aavsoTabId) {
  const values = await chrome.storage.session.get(null);
  return Object.values(values).find(
    (candidate) => candidate?.aavsoTabId === aavsoTabId,
  ) ?? null;
}

async function removePending(jobId) {
  await chrome.storage.session.remove(pendingKey(jobId));
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === "EXORELAY_STATUS") {
    chrome.tabs.query({ url: "https://apps.aavso.org/exosite/submit*" }).then((tabs) => {
      sendResponse({
        installed: true,
        version: chrome.runtime.getManifest().version,
        aavsoTabOpen: tabs.length > 0,
      });
    });
    return true;
  }

  if (message?.type === "EXORELAY_OPEN_LOGIN") {
    chrome.tabs.create({ url: AAVSO_SUBMIT_URL, active: true });
    sendResponse({ ok: true });
    return false;
  }

  if (message?.type === "EXORELAY_SUBMIT") {
    const sourceTabId = sender.tab?.id;
    if (!sourceTabId || !validPayload(message.payload)) {
      sendResponse({ ok: false, error: "Invalid submission request." });
      return false;
    }

    chrome.tabs.create({ url: AAVSO_SUBMIT_URL, active: true })
      .then(async (tab) => {
        if (!tab.id) throw new Error("Could not create the AAVSO submission tab.");
        await savePending({
          sourceTabId,
          aavsoTabId: tab.id,
          payload: message.payload,
        });
        sendResponse({ ok: true, jobId: message.payload.jobId });
      })
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  if (message?.type === "EXORELAY_AAVSO_READY" && sender.tab?.id) {
    pendingByAavsoTab(sender.tab.id).then(async (job) => {
      if (job) {
        await chrome.tabs.sendMessage(sender.tab.id, {
          type: "EXORELAY_FILL_SUBMISSION",
          payload: job.payload,
        });
      }
      sendResponse({ ok: true });
    }).catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  if (message?.type === "EXORELAY_SUBMISSION_RESULT") {
    pendingByJobId(message.jobId).then(async (job) => {
      if (!job) {
        sendResponse({ ok: false, error: "Submission state expired." });
        return;
      }
      chrome.tabs.sendMessage(job.sourceTabId, {
        type: "EXORELAY_SUBMISSION_RESULT",
        result: message.result,
      }).catch(() => undefined);
      if (message.result?.ok) {
        chrome.tabs.remove(job.aavsoTabId).catch(() => undefined);
      } else {
        chrome.tabs.update(job.aavsoTabId, { active: true }).catch(() => undefined);
      }
      await removePending(message.jobId);
      sendResponse({ ok: true });
    }).catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  return false;
});

function validPayload(payload) {
  return Boolean(
    payload &&
      typeof payload.jobId === "string" &&
      typeof payload.telescope === "string" &&
      typeof payload.observatory === "string" &&
      Array.isArray(payload.files) &&
      payload.files.length >= 2,
  );
}
