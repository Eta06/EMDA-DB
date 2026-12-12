// Loaded only by the local operator process. The fragment is a temporary
// capability for that process, never a database credential.
(() => {
  "use strict";
  const capability = location.hash.slice(1);
  history.replaceState(null, "", "/");
  const messages = {
    unauthorized: "Open the private link from the running Harbor process again.",
    forbidden: "Project-wide admin access is required.",
    busy: "Another operation is in progress. Refresh before trying again.",
    limit: "The operation exceeds this project's limits.",
    invalid_operation: "This project does not support that operation.",
    invalid_request: "Check the project confirmation and server version.",
    unavailable: "Could not reach the configured project.",
    audit_unavailable: "The audit log is unavailable. No operation was sent.",
    outcome_unknown: "The request may have completed. Check project state and the audit log before acting again.",
  };
  function failure(code) {
    return Object.assign(new Error(messages[code] || "Harbor declined the request."), {code});
  }
  async function request(action, confirmation) {
    if (!/^[a-f0-9]{64}$/.test(capability)) throw failure("unauthorized");
    let reply;
    try {
      const response = await fetch("/control", {
        method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
        headers: {"Content-Type": "application/json", Authorization: "Bearer " + capability},
        body: JSON.stringify(action === "reclaim" ? {action, confirmation} : {action}),
        signal: AbortSignal.timeout(65000),
      });
      reply = await response.json();
      if (!reply || typeof reply.ok !== "boolean" || response.ok !== reply.ok) throw Error();
      if (reply.ok && reply.result && typeof reply.result === "object") return reply.result;
      if (reply.ok || typeof reply.error !== "string") throw Error();
    } catch {
      throw failure(action === "refresh" ? "unavailable" : "outcome_unknown");
    }
    throw failure(reply.error);
  }
  window.HarborLive = Object.freeze({request});
})();
