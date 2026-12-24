export async function fetchTask() {
  const response = await fetch("/api/task");
  if (!response.ok) throw Error();
  return response.text();
}

export async function postJson(url, token, payload, fallbackError = "请稍后重试") {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Inkloop": token },
    body: JSON.stringify(payload),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Error(data.error || fallbackError);
  return data;
}

export async function fetchArtifactMeta(id) {
  const response = await fetch("/api/artifacts/" + encodeURIComponent(id) + "/meta");
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const err = Error(data.error || "无法读取文件信息");
    err.status = response.status;
    throw err;
  }
  return data;
}

export async function fetchArtifactText(id) {
  const response = await fetch("/api/artifacts/" + encodeURIComponent(id) + "/raw");
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const err = Error(data.error || "无法读取文件内容");
    err.status = response.status;
    throw err;
  }
  return response.text();
}
