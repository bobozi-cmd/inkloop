export class ApiClient {
  constructor(fetchImpl = (...args) => globalThis.fetch(...args)) {
    this._fetch = fetchImpl;
    this.token = null;
  }

  setToken(token) {
    this.token = token || null;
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

  async fetchArtifactMeta(id) {
    const response = await this._fetch("/api/artifacts/" + encodeURIComponent(id) + "/meta");
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = Error(data.error || "无法读取文件信息");
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async fetchArtifactText(id) {
    const response = await this._fetch("/api/artifacts/" + encodeURIComponent(id) + "/raw");
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const err = Error(data.error || "无法读取文件内容");
      err.status = response.status;
      throw err;
    }
    return response.text();
  }
}
