import { afterEach, describe, expect, it, vi } from "vitest";
import { copyToClipboard } from "../clipboard";

describe("clipboard utils", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("returns false for empty text without touching browser APIs", async () => {
    const writeText = vi.fn();
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    expect(await copyToClipboard("")).toBe(false);
    expect(writeText).not.toHaveBeenCalled();
  });

  it("uses navigator.clipboard.writeText when available", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    const ok = await copyToClipboard("hello-world");
    expect(ok).toBe(true);
    expect(writeText).toHaveBeenCalledWith("hello-world");
  });

  it("falls back to offscreen textarea + document.execCommand when navigator.clipboard fails", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("insecure context"));
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    const attrs: Record<string, string> = {};
    const fakeTextarea = {
      value: "",
      style: {} as Record<string, string>,
      setAttribute: vi.fn((k: string, v: string) => {
        attrs[k] = v;
      }),
      focus: vi.fn(),
      select: vi.fn(),
      setSelectionRange: vi.fn(),
    };
    const appendChild = vi.fn();
    const removeChild = vi.fn();
    const execCommand = vi.fn().mockReturnValue(true);

    vi.stubGlobal("document", {
      createElement: vi.fn().mockReturnValue(fakeTextarea),
      body: { appendChild, removeChild },
      execCommand,
    });

    const ok = await copyToClipboard("fallback-secret");
    expect(ok).toBe(true);
    expect(fakeTextarea.value).toBe("fallback-secret");
    expect(attrs.readonly).toBe("");
    expect(fakeTextarea.focus).toHaveBeenCalledOnce();
    expect(fakeTextarea.select).toHaveBeenCalledOnce();
    expect(fakeTextarea.setSelectionRange).toHaveBeenCalledWith(0, "fallback-secret".length);
    expect(appendChild).toHaveBeenCalledWith(fakeTextarea);
    expect(execCommand).toHaveBeenCalledWith("copy");
    expect(removeChild).toHaveBeenCalledWith(fakeTextarea);
  });

  it("returns false cleanly when neither navigator.clipboard nor document is available or execCommand throws", async () => {
    vi.stubGlobal("navigator", {});
    vi.stubGlobal("document", undefined);
    expect(await copyToClipboard("no-dom")).toBe(false);

    vi.stubGlobal("document", {
      createElement: vi.fn(() => {
        throw new Error("dom error");
      }),
    });
    expect(await copyToClipboard("dom-throws")).toBe(false);
  });
});
