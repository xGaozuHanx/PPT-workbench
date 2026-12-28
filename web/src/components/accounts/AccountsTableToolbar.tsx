import { useEffect, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  ChevronLeft,
  ChevronRight,
  Columns3,
  Rows3,
} from "lucide-react";

export type OptionalColId =
  | "group"
  | "account_type"
  | "openai_created"
  | "plan_exp"
  | "status"
  | "token_exp"
  | "mfa_rt"
  | "phone"
  | "iq"
  | "quota"
  | "promo"
  | "updated_at";

export const OPTIONAL_COLUMNS: Array<{ id: OptionalColId; label: string }> = [
  { id: "group", label: "分组" },
  { id: "account_type", label: "类型" },
  { id: "openai_created", label: "注册时间" },
  { id: "plan_exp", label: "订阅到期" },
  { id: "status", label: "状态" },
  { id: "token_exp", label: "Token / Session" },
  { id: "mfa_rt", label: "2FA / RT" },
  { id: "phone", label: "接码" },
  { id: "iq", label: "智商" },
  { id: "quota", label: "剩余额度" },
  { id: "promo", label: "优惠资格" },
  { id: "updated_at", label: "更新时间" },
];

export const COLS_STORAGE_KEY = "workbench_table_hidden_cols_v1";
export const DENSITY_STORAGE_KEY = "workbench_table_density_v1";

export function readHiddenCols(): Set<OptionalColId> {
  try {
    const raw = window.localStorage.getItem(COLS_STORAGE_KEY);
    if (raw) {
      const arr = JSON.parse(raw);
      if (Array.isArray(arr)) return new Set(arr as OptionalColId[]);
    }
  } catch {}
  return new Set();
}

export function readDensity(): "compact" | "normal" {
  try {
    return window.localStorage.getItem(DENSITY_STORAGE_KEY) === "compact" ? "compact" : "normal";
  } catch {}
  return "normal";
}

export function SortableHeaderButton({
  colKey,
  label,
  sortBy,
  sortDir,
  onToggleSort,
}: {
  colKey: string;
  label: string;
  sortBy: string;
  sortDir: "asc" | "desc";
  onToggleSort: (col: string) => void;
}) {
  const active = sortBy === colKey;
  const Icon = active ? (sortDir === "asc" ? ArrowUp : ArrowDown) : ArrowUpDown;
  return (
    <button
      type="button"
      onClick={() => onToggleSort(colKey)}
      className={`inline-flex items-center gap-1 whitespace-nowrap hover:text-indigo-600 ${active ? "text-indigo-700" : ""}`}
    >
      {label}
      <Icon className={`h-3 w-3 ${active ? "text-indigo-600" : "text-slate-300"}`} />
    </button>
  );
}

interface ToolbarProps {
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
  density: "compact" | "normal";
  hiddenCols: Set<OptionalColId>;
  onToggleDensity: () => void;
  onToggleCol: (id: OptionalColId) => void;
  onShowAllCols: () => void;
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
}

export function AccountsTableToolbar({
  total,
  page,
  pageSize,
  totalPages,
  density,
  hiddenCols,
  onToggleDensity,
  onToggleCol,
  onShowAllCols,
  onPageChange,
  onPageSizeChange,
}: ToolbarProps) {
  const [showColMenu, setShowColMenu] = useState(false);
  const [pageJump, setPageJump] = useState(String(page));
  const colMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setPageJump(String(page));
  }, [page]);

  const commitPageJump = () => {
    const parsed = Number.parseInt(pageJump.trim(), 10);
    if (!Number.isFinite(parsed)) {
      setPageJump(String(page));
      return;
    }
    const clamped = Math.max(1, Math.min(totalPages, parsed));
    setPageJump(String(clamped));
    if (clamped !== page) {
      onPageChange(clamped);
    }
  };

  useEffect(() => {
    if (!showColMenu) return;
    const onDocDown = (e: MouseEvent) => {
      if (colMenuRef.current && !colMenuRef.current.contains(e.target as Node)) {
        setShowColMenu(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        e.stopPropagation();
        setShowColMenu(false);
      }
    };
    document.addEventListener("mousedown", onDocDown);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [showColMenu]);

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-slate-50/70 px-4 py-2 text-xs text-slate-600">
      <div className="flex items-center gap-3">
        <span>
          共 <b className="font-mono text-slate-900">{total}</b> 个账号 · 第 <b className="font-mono">{page}</b> /{" "}
          {totalPages} 页
        </span>
        <span className="hidden text-[11px] text-slate-400 md:inline">双击行看详情 · 按 / 搜邮箱</span>
      </div>

      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={onToggleDensity}
          title="切换表格行高（紧凑 / 标准）"
          className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-100"
        >
          <Rows3 className="h-3 w-3" />
          {density === "compact" ? "紧凑" : "标准"}
        </button>

        <div ref={colMenuRef} className="relative">
          <button
            type="button"
            onClick={() => setShowColMenu((v) => !v)}
            title="自定义显示列"
            className={`inline-flex items-center gap-1 rounded border px-2 py-1 text-[11px] transition ${
              hiddenCols.size > 0
                ? "border-indigo-300 bg-indigo-50 text-indigo-700"
                : "border-slate-200 bg-white text-slate-600 hover:bg-slate-100"
            }`}
          >
            <Columns3 className="h-3 w-3" />
            列显示
            {hiddenCols.size > 0 && (
              <span className="font-mono text-[10px]">
                ({OPTIONAL_COLUMNS.length - hiddenCols.size}/{OPTIONAL_COLUMNS.length})
              </span>
            )}
          </button>
          {showColMenu && (
            <div className="absolute bottom-full right-0 z-30 mb-1.5 w-44 rounded-xl border border-slate-200 bg-white p-2 shadow-xl">
              <div className="mb-1.5 flex items-center justify-between px-1 text-[11px] font-semibold text-slate-500">
                <span>显示列</span>
                {hiddenCols.size > 0 && (
                  <button
                    type="button"
                    onClick={onShowAllCols}
                    className="font-normal text-indigo-600 hover:underline"
                  >
                    全部显示
                  </button>
                )}
              </div>
              <div className="space-y-1">
                {OPTIONAL_COLUMNS.map((col) => (
                  <label
                    key={col.id}
                    className="flex cursor-pointer items-center gap-2 rounded-lg px-1.5 py-1 text-xs text-slate-700 hover:bg-slate-100"
                  >
                    <input
                      type="checkbox"
                      checked={!hiddenCols.has(col.id)}
                      onChange={() => onToggleCol(col.id)}
                      className="rounded border-slate-300"
                    />
                    {col.label}
                  </label>
                ))}
              </div>
            </div>
          )}
        </div>

        <select
          value={pageSize}
          onChange={(e) => onPageSizeChange(Number(e.target.value))}
          className="rounded border border-slate-200 bg-white px-2 py-1 text-xs"
        >
          {[50, 100, 200, 500].map((n) => (
            <option key={n} value={n}>
              {n} 条/页
            </option>
          ))}
        </select>
        <button
          type="button"
          disabled={page <= 1}
          onClick={() => onPageChange(Math.max(1, page - 1))}
          className="rounded border border-slate-200 bg-white p-1 hover:bg-slate-100 disabled:opacity-40"
        >
          <ChevronLeft className="h-4 w-4" />
        </button>
        {totalPages > 1 && (
          <div className="inline-flex items-center gap-1 text-[11px] text-slate-500">
            <input
              type="text"
              inputMode="numeric"
              value={pageJump}
              onChange={(e) => setPageJump(e.target.value.replace(/\D+/g, ""))}
              onBlur={commitPageJump}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  commitPageJump();
                }
              }}
              aria-label="跳转页码"
              title="输入页码后按回车直跳"
              className="w-11 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-center font-mono text-xs text-slate-700 outline-none focus:border-indigo-500"
            />
            <span className="font-mono">/ {totalPages}</span>
          </div>
        )}
        <button
          type="button"
          disabled={page >= totalPages}
          onClick={() => onPageChange(Math.min(totalPages, page + 1))}
          className="rounded border border-slate-200 bg-white p-1 hover:bg-slate-100 disabled:opacity-40"
        >
          <ChevronRight className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}
