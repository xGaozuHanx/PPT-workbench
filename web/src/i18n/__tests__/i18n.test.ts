import { afterEach, describe, expect, it, vi } from "vitest";
import { translateZhToEn, ZH_TO_EN_EXACT } from "../zhToEnDict";
import {
  TASK_KIND_FULL_LABELS,
  TASK_KIND_FULL_LABELS_EN,
  TASK_KIND_SHORT_LABELS,
  TASK_KIND_SHORT_LABELS_EN,
  getTaskKindLabel,
} from "../../utils/taskLabels";

function createStorageMock(initial: Record<string, string> = {}) {
  const data = new Map<string, string>(Object.entries(initial));
  return {
    getItem: vi.fn((k: string) => (data.has(k) ? data.get(k)! : null)),
    setItem: vi.fn((k: string, v: string) => {
      data.set(k, v);
    }),
  };
}

describe("i18n dictionary and locale store", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("translates exact UI labels, parameterized patterns, and multi-segment text cleanly", () => {
    expect(translateZhToEn("账号工作台")).toBe("Accounts");
    expect(translateZhToEn("业务监控")).toBe("Monitor");
    expect(translateZhToEn("  系统设置  ")).toBe("  Settings  ");
    expect(translateZhToEn("Already English")).toBe("Already English");

    expect(translateZhToEn("全选 (42)")).toBe("Select All (42)");
    expect(translateZhToEn("保存更改 (3)")).toBe("Save Changes (3)");
    expect(translateZhToEn("已提交任务 t-123（5 个账号）")).toBe("Submitted task t-123 (5 accounts)");
    expect(translateZhToEn("剩 3天4h")).toBe("3d 4h left");
    expect(translateZhToEn("满血 音频+18")).toBe("Full Audio+18");
    expect(translateZhToEn("上次迁移：未迁移 · 换绑记录：0 条")).toBe("Last Migration: Never · Rebind Records: 0");
    expect(translateZhToEn("账号工作台 · 业务监控")).toBe("Accounts · Monitor");
    expect(Object.keys(ZH_TO_EN_EXACT).length).toBeGreaterThan(250);
  });

  it("keeps Chinese and English task kind labels 100% aligned", () => {
    const zhShortKeys = Object.keys(TASK_KIND_SHORT_LABELS).sort();
    expect(Object.keys(TASK_KIND_FULL_LABELS).sort()).toEqual(zhShortKeys);
    expect(Object.keys(TASK_KIND_SHORT_LABELS_EN).sort()).toEqual(zhShortKeys);
    expect(Object.keys(TASK_KIND_FULL_LABELS_EN).sort()).toEqual(zhShortKeys);

    expect(getTaskKindLabel("protocol_login", "short", "zh")).toBe("协议登录");
    expect(getTaskKindLabel("protocol_login", "short", "en")).toBe("Login");
    expect(getTaskKindLabel("protocol_login", "full", "en")).toBe("Pure-HTTP Protocol Login");
  });

  it("persists locale switches to localStorage and toggles cleanly", async () => {
    const storage = createStorageMock({ workbench_locale_v1: "en" });
    vi.stubGlobal("window", { localStorage: storage });

    const mod = await import("../../store/localeStore");
    expect(mod.getLocale()).toBe("en");
    expect(mod.tx("中文", "English")).toBe("English");
    expect(mod.translateUiText("业务监控")).toBe("Monitor");

    const next = mod.toggleLocale();
    expect(next).toBe("zh");
    expect(storage.setItem).toHaveBeenCalledWith("workbench_locale_v1", "zh");
    expect(mod.translateUiText("业务监控")).toBe("业务监控");

    mod.setLocale("en");
    expect(mod.getLocale()).toBe("en");
  });
});
