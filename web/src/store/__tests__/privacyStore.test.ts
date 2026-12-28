import { afterEach, describe, expect, it, vi } from "vitest";

let capturedSubscribe: ((cb: () => void) => () => void) | null = null;

vi.mock("react", () => ({
  useSyncExternalStore: <T,>(
    subscribe: (cb: () => void) => () => void,
    getSnapshot: () => T,
  ): T => {
    capturedSubscribe = subscribe;
    return getSnapshot();
  },
}));

function createStorageMock(initial: Record<string, string> = {}) {
  const data = new Map<string, string>(Object.entries(initial));
  return {
    getItem: vi.fn((k: string) => (data.has(k) ? data.get(k)! : null)),
    setItem: vi.fn((k: string, v: string) => {
      data.set(k, v);
    }),
  };
}

describe("privacyStore", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
    capturedSubscribe = null;
  });

  it("masks emails across standard, short-local, non-email, and unmasked cases", async () => {
    const { maskEmail } = await import("../privacyStore");

    expect(maskEmail("alice.demo@example.com", false)).toBe("alice.demo@example.com");
    expect(maskEmail("", true)).toBe("");
    expect(maskEmail("alice.demo@example.com", true)).toBe("al••••@example.com");
    expect(maskEmail("ab@example.com", true)).toBe("a••••@example.com");
    expect(maskEmail("x@example.com", true)).toBe("x••••@example.com");
    expect(maskEmail("noatsign", true)).toBe("no••••");
    expect(maskEmail("ab", true)).toBe("••••");
  });

  it("reads persisted initial mask state from localStorage, toggles, and notifies subscribers", async () => {
    const storage = createStorageMock({ workbench_privacy_mask_v1: "true" });
    vi.stubGlobal("window", { localStorage: storage });

    const mod = await import("../privacyStore");
    expect(mod.usePrivacyMask()).toBe(true);

    const listener = vi.fn();
    const unsub = capturedSubscribe!(listener);

    // Setting identical state is a no-op
    mod.setPrivacyMask(true);
    expect(listener).not.toHaveBeenCalled();

    // Toggling updates state, persists to localStorage, and notifies listener
    const toggled = mod.togglePrivacyMask();
    expect(toggled).toBe(false);
    expect(mod.usePrivacyMask()).toBe(false);
    expect(storage.setItem).toHaveBeenCalledWith("workbench_privacy_mask_v1", "false");
    expect(listener).toHaveBeenCalledTimes(1);

    mod.setPrivacyMask(true);
    expect(storage.setItem).toHaveBeenCalledWith("workbench_privacy_mask_v1", "true");
    expect(listener).toHaveBeenCalledTimes(2);

    unsub();
    mod.setPrivacyMask(false);
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("degrades safely when localStorage throws", async () => {
    vi.stubGlobal("window", {
      localStorage: {
        getItem: () => {
          throw new Error("denied");
        },
        setItem: () => {
          throw new Error("quota");
        },
      },
    });

    const mod = await import("../privacyStore");
    expect(mod.usePrivacyMask()).toBe(false);
    expect(mod.togglePrivacyMask()).toBe(true);
    expect(mod.usePrivacyMask()).toBe(true);
  });
});
