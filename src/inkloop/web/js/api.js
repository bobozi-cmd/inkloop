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
