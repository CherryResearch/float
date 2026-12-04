import { afterEach, describe, expect, it, vi } from "vitest";
import { registerPush, unregisterPush } from "../push";

function mockPushBrowser() {
  const subscription = {
    toJSON: () => ({ endpoint: "https://example.invalid/push" }),
    unsubscribe: vi.fn().mockResolvedValue(true),
  };
  const registration = {
    pushManager: {
      subscribe: vi.fn().mockResolvedValue(subscription),
      getSubscription: vi.fn().mockResolvedValue(subscription),
    },
  };
  vi.stubGlobal("Notification", { requestPermission: async () => "granted" });
  vi.stubGlobal("navigator", {
    serviceWorker: {
      register: async () => registration,
      getRegistration: async () => registration,
    },
  });
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  return { fetch, subscription };
}

describe("push notification settings", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("reports a rejected subscription and allows the user to retry", async () => {
    const { fetch } = mockPushBrowser();
    const publicKey = { ok: true, json: async () => ({ enabled: true, publicKey: "AQID" }) };
    fetch.mockResolvedValueOnce(publicKey).mockResolvedValueOnce({ ok: false, status: 503 });
    await expect(registerPush()).rejects.toThrow(/503/);

    fetch.mockResolvedValueOnce(publicKey).mockResolvedValueOnce({ ok: true });
    await expect(registerPush()).resolves.toBe(true);
  });

  it("keeps the browser subscription until Float accepts the disable request", async () => {
    const { fetch, subscription } = mockPushBrowser();
    fetch.mockResolvedValueOnce({ ok: false, status: 503 });
    await expect(unregisterPush()).rejects.toThrow(/503/);
    expect(subscription.unsubscribe).not.toHaveBeenCalled();

    fetch.mockResolvedValueOnce({ ok: true });
    await unregisterPush();
    expect(subscription.unsubscribe).toHaveBeenCalledOnce();
  });

  it("keeps a confirmed disable when browser cleanup fails", async () => {
    const { fetch, subscription } = mockPushBrowser();
    fetch.mockResolvedValueOnce({ ok: true });
    subscription.unsubscribe.mockRejectedValueOnce(new Error("Browser offline"));
    vi.spyOn(console, "warn").mockImplementation(() => {});
    await unregisterPush();
    expect(subscription.unsubscribe).toHaveBeenCalledOnce();
  });
});
