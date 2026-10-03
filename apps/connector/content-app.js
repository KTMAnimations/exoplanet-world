window.addEventListener("message", (event) => {
  if (event.source !== window || event.origin !== window.location.origin) return;
  if (event.data?.source !== "transitbridge-web") return;

  const allowedTypes = new Set([
    "TRANSITBRIDGE_STATUS",
    "TRANSITBRIDGE_OPEN_LOGIN",
    "TRANSITBRIDGE_SUBMIT",
  ]);
  if (!allowedTypes.has(event.data.type)) return;

  chrome.runtime.sendMessage({
    type: event.data.type,
    payload: event.data.payload,
  }).then((response) => {
    window.postMessage(
      {
        source: "transitbridge-connector",
        type: `${event.data.type}_RESPONSE`,
        response,
      },
      window.location.origin,
    );
  });
});

chrome.runtime.onMessage.addListener((message) => {
  if (message?.type !== "TRANSITBRIDGE_SUBMISSION_RESULT") return;
  window.postMessage(
    {
      source: "transitbridge-connector",
      type: "TRANSITBRIDGE_SUBMISSION_RESULT",
      result: message.result,
    },
    window.location.origin,
  );
});
