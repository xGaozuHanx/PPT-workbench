import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LogEvent } from "../../types";

let capturedSubscribe: ((listener: () => void) => () => void) | null = null;
let capturedGetSnapshot: (() => LogEvent[]) | null = null;

vi.mock("react", () => ({
  useSyncExternalStore: <T,>(
    subscribe: (listener: () => void) => () => void,
    getSnapshot: () => T,
  ): T => {
    capturedSubscribe = subscribe;
    capturedGetSnapshot = getSnapshot as unknown as () => LogEvent[];
    return getSnapshot();
  },
}));

import {
  clearEventLogs,
  clearEventLogsByTask,
  pushEventLog,
  setEventLogs,
  useEventLogs,
} from "../eventStore";

function makeLog(seq: number, message: string, opts: { epoch?: number; ts?: string; task_id?: string } = {}): LogEvent {
  return {
    seq,
    type: "log",
    ts: opts.ts ?? "12:00:00",
    epoch: opts.epoch ?? 1000 + seq,
    data: {
      level: "info",
      message,
      task_id: opts.task_id ?? "",
    },
  };
}

describe("eventStore", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("window", {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
      requestAnimationFrame: (cb: FrameRequestCallback) =>
        globalThis.setTimeout(() => cb(Date.now()), 16) as unknown as number,
      cancelAnimationFrame: (id: number) => globalThis.clearTimeout(id),
    });
    vi.stubGlobal("document", { hidden: false });
    clearEventLogs();
    useEventLogs();
  });

  afterEach(() => {
    clearEventLogs();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("coalesces rapid pushEventLog calls in an 80ms + rAF window and sorts chronologically", () => {
    const listener = vi.fn();
    const unsub = capturedSubscribe!(listener);

    pushEventLog(makeLog(2, "second", { epoch: 200 }));
    pushEventLog(makeLog(1, "first", { epoch: 100 }));
    pushEventLog(makeLog(2, "second", { epoch: 200 })); // duplicate ts+seq+message

    // Not flushed before the 80ms window elapses
    expect(listener).not.toHaveBeenCalled();
    expect(capturedGetSnapshot!()).toEqual([]);

    vi.advanceTimersByTime(80);
    // Waiting for rAF callback
    expect(listener).not.toHaveBeenCalled();

    vi.advanceTimersByTime(16);
    expect(listener).toHaveBeenCalledTimes(1);
    const snap = capturedGetSnapshot!();
    expect(snap.map((x) => x.data.message)).toEqual(["first", "second"]);
    unsub();
  });

  it("setEventLogs merges snapshot with buffered live logs without duplicates", () => {
    pushEventLog(makeLog(10, "live-only", { epoch: 500, ts: "12:00:10" }));
    pushEventLog(makeLog(9, "overlap", { epoch: 400, ts: "12:00:09" }));

    setEventLogs([
      makeLog(8, "history-1", { epoch: 300, ts: "12:00:08" }),
      makeLog(9, "overlap", { epoch: 400, ts: "12:00:09" }),
    ]);

    const snap = useEventLogs();
    expect(snap.map((x) => x.data.message)).toEqual(["history-1", "overlap", "live-only"]);
  });

  it("caps stored logs at 650 newest entries", () => {
    const bulk: LogEvent[] = [];
    for (let i = 1; i <= 700; i += 1) {
      bulk.push(makeLog(i, `msg-${i}`, { epoch: i }));
    }
    setEventLogs(bulk);

    const snap = useEventLogs();
    expect(snap).toHaveLength(650);
    expect(snap[0].seq).toBe(51);
    expect(snap[snap.length - 1].seq).toBe(700);
  });

  it("clearEventLogsByTask flushes pending logs, removes matching task_id only, and clears all on empty id", () => {
    setEventLogs([
      makeLog(1, "t1-a", { task_id: "task-1", epoch: 10 }),
      makeLog(2, "t2-a", { task_id: "task-2", epoch: 20 }),
    ]);
    pushEventLog(makeLog(3, "t1-pending", { task_id: "task-1", epoch: 30 }));
    pushEventLog(makeLog(4, "t2-pending", { task_id: "task-2", epoch: 40 }));

    clearEventLogsByTask("task-1");
    expect(useEventLogs().map((x) => x.data.message)).toEqual(["t2-a", "t2-pending"]);

    const listener = vi.fn();
    const unsub = capturedSubscribe!(listener);
    // Clearing non-existent task emits nothing
    clearEventLogsByTask("task-missing");
    expect(listener).not.toHaveBeenCalled();

    // Empty taskId clears everything
    clearEventLogsByTask("");
    expect(useEventLogs()).toEqual([]);
    expect(listener).toHaveBeenCalledTimes(1);

    // Clearing already-empty store does not re-emit
    clearEventLogs();
    expect(listener).toHaveBeenCalledTimes(1);
    unsub();
  });
});
