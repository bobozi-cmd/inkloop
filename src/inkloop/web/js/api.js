export class ApiClient {
  constructor(fetchImpl = (...args) => globalThis.fetch(...args)) {
    this._fetch = fetchImpl;
    this.token = null;
  }

  setToken(token) {
    this.token = token || null;
  }

  static artifactUrl(id, endpoint, { revId = null, download = false } = {}) {
    const params = new URLSearchParams();
    if (revId != null) params.set("rev", String(revId));
    if (download) params.set("download", "1");
    const qs = params.toString();
    return "/api/artifacts/" + encodeURIComponent(id) + "/" + endpoint + (qs ? "?" + qs : "");
  }

  async fetchTask() {
    const response = await this._fetch("/api/task");
    if (!response.ok) throw Error("无法连接本地服务");
    return response.text();
  }

  async post(url, payload, fallbackError = "请稍后重试") {
    const response = await this._fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Inkloop": this.token || "" },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = Error(data.error || fallbackError);
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async fetchArtifactMeta(id, revId = null) {
    const response = await this._fetch(ApiClient.artifactUrl(id, "meta", { revId }));
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = Error(data.error || "无法读取文件信息");
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async fetchArtifactText(id, revId = null) {
    const response = await this._fetch(ApiClient.artifactUrl(id, "raw", { revId }));
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const err = Error(data.error || "无法读取文件内容");
      err.status = response.status;
      throw err;
    }
    return response.text();
  }
}
