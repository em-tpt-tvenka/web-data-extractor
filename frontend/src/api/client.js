const BASE = "/api/v1";

async function request(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const text = await res.text();
  const body = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const message = body?.error?.message || body?.detail || res.statusText;
    const error = new Error(message);
    error.status = res.status;
    throw error;
  }
  return body;
}

export const get = (path) => request(path);
export const post = (path, data) =>
  request(path, { method: "POST", body: data !== undefined ? JSON.stringify(data) : undefined });
export const patch = (path, data) =>
  request(path, { method: "PATCH", body: JSON.stringify(data ?? {}) });
export const put = (path, data) =>
  request(path, { method: "PUT", body: JSON.stringify(data ?? {}) });
export const del = (path) => request(path, { method: "DELETE" });
// multipart/form-data upload: headers explicitly unset so the browser sets
// its own Content-Type with the multipart boundary (JSON's can't be reused).
export const postForm = (path, formData) =>
  request(path, { method: "POST", body: formData, headers: undefined });

export const downloadUrl = (path) => `${BASE}${path}`;
