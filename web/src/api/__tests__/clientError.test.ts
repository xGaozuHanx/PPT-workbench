import { describe, expect, it } from "vitest";
import { formatHttpErrorDetail } from "../client";

describe("formatHttpErrorDetail", () => {
  it("formats FastAPI 422 validation error array cleanly instead of [object Object]", () => {
    const raw = JSON.stringify({
      detail: [
        { loc: ["body", "emails"], msg: "List should have at most 200 items after validation" },
        { loc: ["body", "seats"], msg: "Input should be greater than or equal to 1" },
      ],
    });
    const out = formatHttpErrorDetail(422, raw);
    expect(out).not.toContain("[object Object]");
    expect(out).toContain("emails: List should have at most 200 items");
    expect(out).toContain("seats: Input should be greater than or equal to 1");
  });

  it("handles plain text and HTML non-JSON error responses without throwing", () => {
    expect(formatHttpErrorDetail(502, "<html>502 Bad Gateway</html>")).toBe("<html>502 Bad Gateway</html>");
    expect(formatHttpErrorDetail(500, "")).toBe("HTTP 500");
    expect(formatHttpErrorDetail(400, JSON.stringify({ detail: "订单不存在" }))).toBe("订单不存在");
  });
});
