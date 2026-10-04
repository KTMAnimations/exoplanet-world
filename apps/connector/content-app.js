window.addEventListener("message", (event) => {
  if (event.source !== window || event.origin !== window.location.origin) return;
  if (event.data?.source !== "exorelay-web") return;

  const allowedTypes = new Set([
    "EXORELAY_STATUS",
    "EXORELAY_OPEN_LOGIN",
    "EXORELAY_SUBMIT",
  ]);
  if (!allowedTypes.has(event.data.type)) return;

  chrome.runtime.sendMessage({
    type: event.data.type,
    payload: event.data.payload,
  }).then((response) => {
    window.postMessage(
      {
        source: "exorelay-connector",
        type: `${event.data.type}_RESPONSE`,
        response,
      },
      window.location.origin,
    );
  });
});

chrome.runtime.onMessage.addListener((message) => {
  if (message?.type !== "EXORELAY_SUBMISSION_RESULT") return;
  window.postMessage(
    {
      source: "exorelay-connector",
      type: "EXORELAY_SUBMISSION_RESULT",
      result: message.result,
    },
    window.location.origin,
  );
});
