import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import { maskEmail, usePrivacyMask } from "../../store/privacyStore";
import type { AccountSummary } from "../../types";
import { copyToClipboard } from "../../utils/clipboard";
import { AccountsTableRow } from "./AccountsTableRow";
import {
  AccountsTableToolbar,
  COLS_STORAGE_KEY,
  DENSITY_STORAGE_KEY,
  OPTIONAL_COLUMNS,
  readDensity,
  readHiddenCols,
  SortableHeaderButton,
  type OptionalColId,
} from "./AccountsTableToolbar";

interface Props {
  items: AccountSummary[];
  loading: boolean;
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
  sortBy: string;
  sortDir: "asc" | "desc";
  selectedSet: Set<string>;
  onToggleSort: (col: string) => void;
  onToggleAllOnPage: () => void;
  onToggleOne: (email: string, shiftKey?: boolean) => void;
  onInspectAccount: (email: string) => void;
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

export function AccountsTable({
  items,
  loading,
  total,
  page,
  pageSize,
  totalPages,
  sortBy,
  sortDir,
  selectedSet,
  onToggleSort,
  onToggleAllOnPage,
  onToggleOne,
  onInspectAccount,
  onPageChange,
  onPageSizeChange,
  onToast,
}: Props) {
  const [hiddenCols, setHiddenCols] = useState<Set<OptionalColId>>(readHiddenCols);
  const [density, setDensity] = useState<"compact" | "normal">(readDensity);
  const [copiedTotp, setCopiedTotp] = useState<{ email: string; code: string } | null>(null);
  const hideEmail = usePrivacyMask();

  // Keep row callback identities stable so React.memo skips unaffected rows on selection/scroll
  const callbacksRef = useRef({ onToggleOne, onInspectAccount, onToast, hideEmail });
  callbacksRef.current = { onToggleOne, onInspectAccount, onToast, hideEmail };

  const stableToggleOne = useCallback((email: string, shiftKey?: boolean) => {
    callbacksRef.current.onToggleOne(email, shiftKey);
  }, []);

  const stableInspectAccount = useCallback((email: string) => {
    callbacksRef.current.onInspectAccount(email);
  }, []);

  const stableToast = useCallback((msg: string, tone?: "ok" | "err") => {
    callbacksRef.current.onToast(msg, tone);
  }, []);

  const stableCopyTotp = useCallback((email: string) => {
    void (async () => {
      try {
        const res = await api.getAccountTotp(email);
        const ok = await copyToClipboard(res.code);
        if (!ok) {
          callbacksRef.current.onToast("复制 2FA 码失败，请重试", "err");
          return;
        }
        setCopiedTotp({ email, code: res.code });
        callbacksRef.current.onToast(
          `已复制 ${maskEmail(email, callbacksRef.current.hideEmail)} 实时 2FA 码：${res.code}（剩余 ${res.remaining}s）`,
        );
        window.setTimeout(() => {
          setCopiedTotp((cur) => (cur?.email === email ? null : cur));
        }, 2200);
      } catch (e) {
        callbacksRef.current.onToast(String(e), "err");
      }
    })();
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem(COLS_STORAGE_KEY, JSON.stringify(Array.from(hiddenCols)));
    } catch {}
  }, [hiddenCols]);

  useEffect(() => {
    try {
      window.localStorage.setItem(DENSITY_STORAGE_KEY, density);
    } catch {}
  }, [density]);

  const show = (id: OptionalColId) => !hiddenCols.has(id);
  const toggleCol = useCallback((id: OptionalColId) => {
    setHiddenCols((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const visibleColCount = 3 + OPTIONAL_COLUMNS.filter((c) => show(c.id)).length;

  return (
    <div className="glass-table-shell rounded-2xl border border-slate-200 bg-white shadow-lg shadow-slate-900/5 dark:shadow-black/30">
      <div className="max-h-[calc(100vh-336px)] min-h-[260px] overflow-auto">
        <table className="w-full border-collapse text-left text-xs">
          <thead className="sticky top-0 z-20 border-b border-slate-200 bg-slate-50 text-[11px] font-semibold text-slate-500">
            <tr>
              <th className="sticky left-0 z-30 w-9 min-w-[36px] sticky-col-head-bg px-3 py-2.5">
                <input
                  type="checkbox"
                  checked={items.length > 0 && items.every((x) => selectedSet.has(x.email))}
                  onChange={onToggleAllOnPage}
                  className="rounded border-slate-300"
                />
              </th>
              <th className="sticky left-9 z-30 min-w-[210px] sticky-col-head-bg border-r border-slate-200/70 px-3 py-2.5">
                <SortableHeaderButton
                  colKey="email"
                  label="邮箱"
                  sortBy={sortBy}
                  sortDir={sortDir}
                  onToggleSort={onToggleSort}
                />
              </th>
              {show("group") && (
                <th className="px-2.5 py-2.5">
                  <SortableHeaderButton
                    colKey="group"
                    label="分组"
                    sortBy={sortBy}
                    sortDir={sortDir}
                    onToggleSort={onToggleSort}
                  />
                </th>
              )}
              {show("account_type") && (
                <th className="px-2.5 py-2.5">
                  <SortableHeaderButton
                    colKey="account_type"
                    label="类型"
                    sortBy={sortBy}
                    sortDir={sortDir}
                    onToggleSort={onToggleSort}
                  />
                </th>
              )}
              {show("openai_created") && (
                <th className="px-2.5 py-2.5">
                  <SortableHeaderButton
                    colKey="openai_created_ts"
                    label="注册时间"
                    sortBy={sortBy}
                    sortDir={sortDir}
                    onToggleSort={onToggleSort}
                  />
                </th>
              )}
              {show("plan_exp") && (
                <th className="px-2.5 py-2.5">
                  <SortableHeaderButton
                    colKey="plan_exp"
                    label="订阅到期"
                    sortBy={sortBy}
                    sortDir={sortDir}
                    onToggleSort={onToggleSort}
                  />
                </th>
              )}
              {show("status") && (
                <th className="px-2.5 py-2.5">
                  <SortableHeaderButton
                    colKey="status"
                    label="状态"
                    sortBy={sortBy}
                    sortDir={sortDir}
                    onToggleSort={onToggleSort}
                  />
                </th>
              )}
              {show("token_exp") && (
                <th className="px-2.5 py-2.5">
                  <SortableHeaderButton
                    colKey="token_exp"
                    label="Token / Session"
                    sortBy={sortBy}
                    sortDir={sortDir}
                    onToggleSort={onToggleSort}
                  />
                </th>
              )}
              {show("mfa_rt") && <th className="whitespace-nowrap px-2.5 py-2.5">2FA / RT</th>}
              {show("phone") && <th className="whitespace-nowrap px-2.5 py-2.5">接码</th>}
              {show("iq") && <th className="whitespace-nowrap px-2.5 py-2.5">智商</th>}
              {show("quota") && <th className="whitespace-nowrap px-2.5 py-2.5">剩余额度</th>}
              {show("promo") && <th className="whitespace-nowrap px-2.5 py-2.5">优惠资格</th>}
              {show("updated_at") && (
                <th className="px-2.5 py-2.5">
                  <SortableHeaderButton
                    colKey="updated_at"
                    label="更新时间"
                    sortBy={sortBy}
                    sortDir={sortDir}
                    onToggleSort={onToggleSort}
                  />
                </th>
              )}
              <th className="w-16 whitespace-nowrap px-2 py-2.5 text-right">快捷</th>
            </tr>
          </thead>

          <tbody className="divide-y divide-slate-100">
            {items.length === 0 ? (
              loading ? (
                Array.from({ length: 8 }).map((_, idx) => (
                  <tr key={idx} className="animate-pulse">
                    <td colSpan={visibleColCount} className="px-4 py-2.5">
                      <div className="flex items-center gap-3">
                        <div className="h-3.5 w-3.5 rounded bg-slate-200" />
                        <div className="h-3.5 w-48 rounded bg-slate-200" />
                        <div className="h-3.5 w-16 rounded bg-slate-100" />
                        <div className="h-3.5 w-20 rounded bg-slate-100" />
                        <div className="ml-auto h-3.5 w-28 rounded bg-slate-100" />
                      </div>
                    </td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan={visibleColCount} className="py-12 text-center text-slate-400">
                    暂无符合条件的账号
                  </td>
                </tr>
              )
            ) : (
              items.map((row) => (
                <AccountsTableRow
                  key={row.email}
                  row={row}
                  checked={selectedSet.has(row.email)}
                  hideEmail={hideEmail}
                  density={density}
                  hiddenCols={hiddenCols}
                  copiedTotpCode={copiedTotp?.email === row.email ? copiedTotp.code : null}
                  onToggleOne={stableToggleOne}
                  onInspectAccount={stableInspectAccount}
                  onCopyTotp={stableCopyTotp}
                  onToast={stableToast}
                />
              ))
            )}
          </tbody>
        </table>
      </div>

      <AccountsTableToolbar
        total={total}
        page={page}
        pageSize={pageSize}
        totalPages={totalPages}
        density={density}
        hiddenCols={hiddenCols}
        onToggleDensity={() => setDensity((d) => (d === "compact" ? "normal" : "compact"))}
        onToggleCol={toggleCol}
        onShowAllCols={() => setHiddenCols(new Set())}
        onPageChange={onPageChange}
        onPageSizeChange={onPageSizeChange}
      />
    </div>
  );
}
