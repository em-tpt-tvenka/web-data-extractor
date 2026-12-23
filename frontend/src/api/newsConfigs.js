import { get, post, del } from "./client";

/** Scheduled News Monitoring configs -- DB-driven recurring Google News
 * extraction (POST creates, Celery beat dispatches jobs for due configs). */
export function createNewsConfig({ name, search, options, frequency }) {
  return post("/news/configs", { name, search, options, frequency });
}

export function listNewsConfigs() {
  return get("/news/configs");
}

export function pauseNewsConfig(configId) {
  return post(`/news/configs/${configId}/pause`);
}

export function resumeNewsConfig(configId) {
  return post(`/news/configs/${configId}/resume`);
}

export function deleteNewsConfig(configId) {
  return del(`/news/configs/${configId}`);
}
