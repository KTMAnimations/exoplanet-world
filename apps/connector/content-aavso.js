const pendingKey = "transitbridge-pending-job";

const existingJobId = sessionStorage.getItem(pendingKey);
if (existingJobId) {
  const bodyText = document.body?.innerText ?? "";
  const success = Boolean(
    document.querySelector(".alert-success") ||
      /successfully submitted|submission complete|thank you for submitting/i.test(bodyText),
  );
  const errorNode = document.querySelector(".alert-danger, .errorlist, [role='alert']");
  if (success || errorNode) {
    chrome.runtime.sendMessage({
      type: "TRANSITBRIDGE_SUBMISSION_RESULT",
      jobId: existingJobId,
      result: {
        ok: success,
        message: success
          ? "AAVSO accepted the submission."
          : errorNode?.textContent?.trim() || "AAVSO rejected the submission.",
        url: window.location.href,
      },
    });
    sessionStorage.removeItem(pendingKey);
  }
}

chrome.runtime.sendMessage({ type: "TRANSITBRIDGE_AAVSO_READY" });

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type !== "TRANSITBRIDGE_FILL_SUBMISSION") return false;
  fillAndSubmit(message.payload)
    .then(() => sendResponse({ ok: true }))
    .catch((error) => {
      chrome.runtime.sendMessage({
        type: "TRANSITBRIDGE_SUBMISSION_RESULT",
        jobId: message.payload?.jobId,
        result: { ok: false, message: error.message, url: window.location.href },
      });
      sendResponse({ ok: false, error: error.message });
    });
  return true;
});

async function fillAndSubmit(payload) {
  const form = document.querySelector("form[enctype='multipart/form-data']");
  const site = document.querySelector("select[name='site']");
  const equipment = document.querySelector("select[name='equipment']");
  const report = document.querySelector("input[name='report'][type='file']");
  const images = document.querySelector("input[name='image'][type='file']");
  const terms = document.querySelector("input[name='terms'][type='checkbox']");

  if (!form || !site || !equipment || !report || !images || !terms) {
    throw new Error("AAVSO is not signed in or its submission form has changed.");
  }

  if (![...site.options].some((option) => option.value === payload.siteId)) {
    throw new Error("The selected AAVSO site is not available in this account.");
  }
  if (![...equipment.options].some((option) => option.value === payload.equipmentId)) {
    throw new Error("The selected AAVSO equipment package is not available in this account.");
  }

  site.value = payload.siteId;
  equipment.value = payload.equipmentId;

  const reportTransfer = new DataTransfer();
  const imageTransfer = new DataTransfer();
  for (const descriptor of payload.files) {
    const file = base64File(descriptor);
    if (descriptor.kind === "report") reportTransfer.items.add(file);
    if (descriptor.kind === "image") imageTransfer.items.add(file);
  }
  if (reportTransfer.files.length !== 1 || imageTransfer.files.length < 1) {
    throw new Error("The submission package must contain one report and at least one image.");
  }

  report.files = reportTransfer.files;
  images.files = imageTransfer.files;
  terms.checked = true;
  sessionStorage.setItem(pendingKey, payload.jobId);
  form.requestSubmit();
}

function base64File(descriptor) {
  if (
    !descriptor ||
    typeof descriptor.name !== "string" ||
    typeof descriptor.mimeType !== "string" ||
    typeof descriptor.base64 !== "string"
  ) {
    throw new Error("TransitBridge supplied a malformed submission file.");
  }
  const binary = atob(descriptor.base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return new File([bytes], descriptor.name, { type: descriptor.mimeType });
}
