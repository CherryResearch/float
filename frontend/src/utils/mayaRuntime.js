import axios from "axios";

export const isLocalRuntimeUrl = (value) => {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) &&
      ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname.toLowerCase()) &&
      !url.username && !url.password;
  } catch {
    return false;
  }
};

export const readMayaRuntime = async (serverUrl, presetId) => {
  const { data } = await axios.get("/api/llm/maya/status", {
    params: { server_url: serverUrl, ...(presetId ? { preset_id: presetId } : {}) },
    timeout: 30000,
  });
  return data?.runtime || data;
};

export const changeMayaRuntime = async (action, serverUrl, presetId, values = {}) => {
  const { data } = await axios.post(`/api/llm/maya/${action}`, {
    server_url: serverUrl,
    ...(presetId ? { preset_id: presetId } : {}),
    ...values,
  }, { timeout: 250000 });
  return data?.runtime || data;
};

export const formatRuntimeMemory = (used, total) => {
  const valid = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0;
  if (!valid(used) || !valid(total) || total <= 0) return "not reported";
  const gib = (value) => (value / 1024 ** 3).toFixed(1);
  return `${gib(used)} / ${gib(total)} GiB`;
};
