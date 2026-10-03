export type ConnectorFile = {
  kind: "report" | "image";
  name: string;
  mimeType: string;
  base64: string;
};

export type AavsoSubmission = {
  jobId: string;
  siteId: string;
  equipmentId: string;
  files: ConnectorFile[];
};

export type ConnectorResult = {
  ok: boolean;
  message: string;
  url?: string;
};

type ConnectorResponse = {
  source: "transitbridge-connector";
  type: string;
  response?: unknown;
  result?: ConnectorResult;
};

function requestConnector<T>(type: string, payload?: unknown, timeout = 2_500): Promise<T> {
  return new Promise((resolve, reject) => {
    const responseType = `${type}_RESPONSE`;
    const timer = window.setTimeout(() => {
      window.removeEventListener("message", listener);
      reject(new Error("TransitBridge connector did not respond."));
    }, timeout);

    const listener = (event: MessageEvent<ConnectorResponse>) => {
      if (event.origin !== window.location.origin) return;
      if (event.data?.source !== "transitbridge-connector") return;
      if (event.data.type !== responseType) return;
      window.clearTimeout(timer);
      window.removeEventListener("message", listener);
      resolve(event.data.response as T);
    };

    window.addEventListener("message", listener);
    window.postMessage({ source: "transitbridge-web", type, payload }, window.location.origin);
  });
}

export function connectorStatus() {
  return requestConnector<{ installed: boolean; aavsoTabOpen: boolean }>(
    "TRANSITBRIDGE_STATUS",
  );
}

export function openAavsoLogin() {
  return requestConnector<{ ok: boolean }>("TRANSITBRIDGE_OPEN_LOGIN");
}

export function submitToAavso(submission: AavsoSubmission) {
  return requestConnector<{ ok: boolean; jobId?: string; error?: string }>(
    "TRANSITBRIDGE_SUBMIT",
    submission,
    8_000,
  );
}

export function onAavsoSubmissionResult(callback: (result: ConnectorResult) => void) {
  const listener = (event: MessageEvent<ConnectorResponse>) => {
    if (event.origin !== window.location.origin) return;
    if (event.data?.source !== "transitbridge-connector") return;
    if (event.data.type !== "TRANSITBRIDGE_SUBMISSION_RESULT" || !event.data.result) return;
    callback(event.data.result);
  };
  window.addEventListener("message", listener);
  return () => window.removeEventListener("message", listener);
}
