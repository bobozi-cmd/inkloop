export class ApiClient {
  constructor(fetchImpl = (...args) => globalThis.fetch(...args)) {
    this._fetch = fetchImpl;
    this.token = null;
    this.projectId = null;
    this.dbId = null;
  }

  setToken(token) {
    this.token = token || null;
  }

  setProjectId(projectId) {
    this.projectId = projectId || null;
  }

  setDbId(dbId) {
    this.dbId = dbId || null;
  }

  static artifactUrl(id, endpoint, { revId = null, download = false, projectId = null } = {}) {
    const params = new URLSearchParams();
    if (projectId) params.set("project", String(projectId));
    if (revId != null) params.set("rev", String(revId));
    if (download) params.set("download", "1");
    const qs = params.toString();
    return "/api/artifacts/" + encodeURIComponent(id) + "/" + endpoint + (qs ? "?" + qs : "");
  }

  artifactUrl(id, endpoint, opts = {}) {
    return ApiClient.artifactUrl(id, endpoint, { projectId: this.projectId, ...opts });
  }

  async fetchProjects({ signal } = {}) {
    const response = await this._fetch("/api/projects", signal ? { signal } : undefined);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = Error(data.error || "无法读取项目列表");
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async fetchTask({ projectId = this.projectId, signal } = {}) {
    const url = projectId ? "/api/task?project=" + encodeURIComponent(projectId) : "/api/task";
    const response = await this._fetch(url, signal ? { signal } : undefined);
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const err = Error(data.error || "无法连接本地服务");
      err.status = response.status;
      if (data.code) err.code = data.code;
      if (Array.isArray(data.conflicts)) err.conflicts = data.conflicts;
      throw err;
    }
    return response.text();
  }

  async post(url, payload, fallbackError = "请稍后重试", { projectId = this.projectId, dbId = this.dbId, signal } = {}) {
    const headers = { "Content-Type": "application/json", "X-Inkloop": this.token || "" };
    if (projectId) headers["X-Inkloop-Project"] = String(projectId);
    if (dbId) headers["X-Inkloop-Db"] = String(dbId);
    const opts = {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    };
    if (signal) opts.signal = signal;
    const response = await this._fetch(url, opts);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = Error(data.error || fallbackError);
      err.status = response.status;
      if (data.code) err.code = data.code;
      throw err;
    }
    return data;
  }

  async fetchArtifactMeta(id, revId = null, { projectId = this.projectId, signal } = {}) {
    const response = await this._fetch(
      ApiClient.artifactUrl(id, "meta", { revId, projectId }),
      signal ? { signal } : undefined
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = Error(data.error || "无法读取文件信息");
      err.status = response.status;
      throw err;
    }
    return data;
  }

  async fetchArtifactText(id, revId = null, { projectId = this.projectId, signal } = {}) {
    const response = await this._fetch(
      ApiClient.artifactUrl(id, "raw", { revId, projectId }),
      signal ? { signal } : undefined
    );
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const err = Error(data.error || "无法读取文件内容");
      err.status = response.status;
      throw err;
    }
    return response.text();
  }
}
