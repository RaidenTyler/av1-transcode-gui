const API_BASE = import.meta.env.VITE_API_BASE ?? "";

export async function api(path, { method = "GET", body, signal } = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.detail || `Request failed: ${response.status}`);
  }
  return payload;
}

export async function apiScan(body, onProgress, { signal } = {}) {
  if (!onProgress) {
    return api("/scan", { method: "POST", body });
  }

  const response = await fetch(`${API_BASE}/scan/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `Request failed: ${response.status}`);
  }

  const reader = response.body?.getReader();
  if (!reader) {
    throw new Error("Scan stream unavailable");
  }

  const decoder = new TextDecoder();
  let buffer = "";
  let result = null;

  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    for (const line of lines) {
      if (!line.trim()) {
        continue;
      }
      const event = JSON.parse(line);
      if (event.type === "progress") {
        onProgress({ phase: event.phase, done: event.done, total: event.total });
      }
      if (event.type === "complete") {
        result = event.result;
      }
      if (event.type === "error") {
        throw new Error(event.detail || "Scan failed");
      }
      if (event.type === "canceled") {
        throw new Error(event.detail || "Scan canceled");
      }
    }
  }

  if (!result) {
    throw new Error("Scan ended without a result");
  }
  return result;
}

export async function apiAnalyze(body, onProgress, onRecommendation) {
  if (!onProgress) {
    return api("/analyze", { method: "POST", body });
  }

  const response = await fetch(`${API_BASE}/analyze/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `Request failed: ${response.status}`);
  }

  const reader = response.body?.getReader();
  if (!reader) {
    throw new Error("Analyze stream unavailable");
  }

  const decoder = new TextDecoder();
  let buffer = "";
  let result = null;

  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    for (const line of lines) {
      if (!line.trim()) {
        continue;
      }
      const event = JSON.parse(line);
      if (event.type === "complete") {
        result = event.result;
        continue;
      }
      if (event.type === "error") {
        throw new Error(event.detail || "Analyze failed");
      }
      if (event.type === "canceled") {
        throw new Error(event.detail || "Analysis canceled");
      }
      onProgress(event);
      if (event.type === "item_complete" && event.recommendation) {
        onRecommendation?.(event.recommendation);
      }
    }
  }

  if (!result) {
    throw new Error("Analyze ended without a result");
  }
  return result;
}
