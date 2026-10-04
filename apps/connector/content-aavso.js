const pendingKey = "exorelay-pending-job";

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
      type: "EXORELAY_SUBMISSION_RESULT",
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

chrome.runtime.sendMessage({ type: "EXORELAY_AAVSO_READY" });

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type !== "EXORELAY_FILL_SUBMISSION") return false;
  fillAndSubmit(message.payload)
    .then(() => sendResponse({ ok: true }))
    .catch((error) => {
      chrome.runtime.sendMessage({
        type: "EXORELAY_SUBMISSION_RESULT",
        jobId: message.payload?.jobId,
        result: { ok: false, message: error.message, url: window.location.href },
      });
      sendResponse({ ok: false, error: error.message });
    });
  return true;
});

async function fillAndSubmit(payload) {
  const form = document.querySelector("form[enctype='multipart/form-data']");
  const site = document.querySelector("select[name='site'], select[name='site_id'], #id_site");
  const equipment = document.querySelector("select[name='equipment'], select[name='equipment_id'], #id_equipment");
  const report = document.querySelector("input[name='report'][type='file'], input[name='data_file'][type='file']");
  const images = document.querySelector("input[name='image'][type='file'], input[name='images'][type='file']");
  const terms = document.querySelector("input[name='terms'][type='checkbox'], input[name='agree'][type='checkbox']");

  if (!form || !site || !equipment || !report || !images || !terms) {
    throw new Error("AAVSO is not signed in or its submission form has changed.");
  }

  selectSetupOption(site, {
    kind: "site",
    labels: [payload.observatory, payload.telescope],
  });
  site.dispatchEvent(new Event("change", { bubbles: true }));
  await waitForOptions(equipment);
  selectSetupOption(equipment, {
    kind: "equipment",
    preferredId: payload.equipmentId,
    labels: [payload.equipmentName, payload.telescope, payload.observatory],
  });
  equipment.dispatchEvent(new Event("change", { bubbles: true }));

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

function selectSetupOption(select, { kind, preferredId, labels }) {
  const options = [...select.options].filter((option) => option.value && !option.disabled);
  const byId = preferredId && options.find((option) => option.value === String(preferredId));
  if (byId) {
    select.value = byId.value;
    return;
  }
  if (options.length === 1) {
    select.value = options[0].value;
    return;
  }
  const desired = labels.filter(Boolean).map(normalize).filter(Boolean);
  const scored = options
    .map((option) => {
      const text = normalize(option.textContent || "");
      const score = desired.reduce((best, label) => {
        if (text === label) return Math.max(best, 100);
        if (text.includes(label) || label.includes(text)) return Math.max(best, 60);
        const tokens = label.split(" ").filter((token) => token.length > 3);
        return Math.max(best, tokens.filter((token) => text.includes(token)).length * 10);
      }, 0);
      return { option, score };
    })
    .sort((left, right) => right.score - left.score);
  if (!scored[0] || scored[0].score === 0 || scored[0].score === scored[1]?.score) {
    throw new Error(`ExoRelay could not identify the ${kind} for this telescope in your AAVSO account.`);
  }
  select.value = scored[0].option.value;
}

function normalize(value) {
  return String(value).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

async function waitForOptions(select) {
  if ([...select.options].some((option) => option.value && !option.disabled)) return;
  await new Promise((resolve) => {
    const observer = new MutationObserver(() => {
      if ([...select.options].some((option) => option.value && !option.disabled)) {
        observer.disconnect();
        resolve();
      }
    });
    observer.observe(select, { childList: true, subtree: true });
    window.setTimeout(() => {
      observer.disconnect();
      resolve();
    }, 3000);
  });
}

function base64File(descriptor) {
  if (
    !descriptor ||
    typeof descriptor.name !== "string" ||
    typeof descriptor.mimeType !== "string" ||
    typeof descriptor.base64 !== "string"
  ) {
    throw new Error("ExoRelay supplied a malformed submission file.");
  }
  const binary = atob(descriptor.base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return new File([bytes], descriptor.name, { type: descriptor.mimeType });
}
