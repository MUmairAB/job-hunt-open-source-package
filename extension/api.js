// Talk to `jhc serve` on this computer. Nothing is sent anywhere else.

export const DEFAULT_SERVER = "http://127.0.0.1:8765";
const SERVER_PATTERN = /^http:\/\/127\.0\.0\.1:([0-9]{2,5})$/;

export class ServerError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export function validServer(address) {
  const match = SERVER_PATTERN.exec(address.trim());
  return match !== null && Number(match[1]) >= 1024 && Number(match[1]) <= 65535;
}

export async function loadSettings() {
  const stored = await chrome.storage.local.get(["server", "token"]);
  return { server: stored.server || DEFAULT_SERVER, token: stored.token || "" };
}

export async function forgetPairing() {
  await chrome.storage.local.remove("token");
}

async function send(server, method, path, headers, body) {
  let response;
  try {
    response = await fetch(server + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
    });
  } catch {
    throw new ServerError("Cannot reach Job-Hunt Copilot. Start it with jhc serve.", 0);
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "";
    throw new ServerError(detail || `Request failed (${response.status}).`, response.status);
  }
  return data;
}

export async function pair(server, code) {
  if (!validServer(server)) {
    throw new ServerError("Use the address jhc serve prints, such as http://127.0.0.1:8765.", 0);
  }
  const reply = await send(
    server.trim(),
    "POST",
    "/api/extension/pair",
    { "Content-Type": "application/json" },
    { code },
  );
  if (typeof reply.token !== "string") throw new ServerError("Pairing failed.", 0);
  await chrome.storage.local.set({ server: server.trim(), token: reply.token });
  return loadSettings();
}

export function request(settings, method, path, body) {
  const headers = { "X-JHC-Extension": settings.token };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  return send(settings.server, method, path, headers, body);
}
