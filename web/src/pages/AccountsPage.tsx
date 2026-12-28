import { lazy, memo, Suspense, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { ArrowUp } from "lucide-react";
import { api } from "../api/client";
import { AccountBatchBar } from "../components/accounts/AccountBatchBar";
import type { BatchModalKind, BatchPromoSubmitConfig } from "../components/accounts/AccountBatchModals";
import { AccountFilterBar } from "../components/accounts/AccountFilterBar";
import { AccountKpiBar } from "../components/accounts/AccountKpiBar";
import { useAccountsTable, type FilterPresetValues } from "../hooks/useAccountsTable";
import type { AccountStats } from "../types";

const LazyAccountBatchModals = lazy(() =>
  import("../components/accounts/AccountBatchModals").then((m) => ({ default: m.AccountBatchModals })),
);
const LazyAccountsCardGrid = lazy(() =>
  import("../components/accounts/AccountsCardGrid").then((m) => ({ default: m.AccountsCardGrid })),
);
const LazyAccountsTable = lazy(() =>
  import("../components/accounts/AccountsTable").then((m) => ({ default: m.AccountsTable })),
);

function AccountsViewSkeleton({ mode }: { mode: "cards" | "table" }) {
  if (mode === "table") {
    return <div className="h-96 animate-pulse rounded-2xl border border-slate-200 bg-white/70" />;
  }
  return (
    <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
      {Array.from({ length: 8 }).map((_, i) => (
        <div key={i} className="h-44 animate-pulse rounded-[22px] border border-slate-200 bg-white/70" />
      ))}
    </div>
  );
}

interface Props {
  refreshSignal: number;
  selectedEmails: string[];
  externalFilterRequest?: { seq: number; preset: FilterPresetValues } | null;
  onChangeSelected: (emails: string[]) => void;
  onVisibleEmailsChange?: (emails: string[]) => void;
  onStatsChange?: (stats: AccountStats | undefined) => void;
  onActiveFiltersChange?: (filters: FilterPresetValues) => void;
  onDockVisibleChange?: (visible: boolean) => void;
  onInspectAccount: (email: string) => void;
  onOpenImport: () => void;
  onOpenExport: () => void;
  onRunTask: (kind: string, emails: string[], config?: Record<string, unknown>) => void;
  onGoPipeline: () => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

const VIEW_MODE_KEY = "workbench_accounts_view_mode_v1";

function readViewMode(): "cards" | "table" {
  try {
    const raw = window.localStorage.getItem(VIEW_MODE_KEY);
    if (raw === "table" || raw === "cards") return raw;
  } catch {}
  return "cards";
}

export const AccountsPage = memo(function AccountsPage({
  refreshSignal,
  selectedEmails,
  externalFilterRequest,
  onChangeSelected,
  onVisibleEmailsChange,
  onStatsChange,
  onActiveFiltersChange,
  onDockVisibleChange,
  onInspectAccount,
  onOpenImport,
  onOpenExport,
  onRunTask,
  onGoPipeline,
  onToast,
}: Props) {
  const [batchModal, setBatchModal] = useState<BatchModalKind>(null);
  const [promoModalDefaults, setPromoModalDefaults] = useState<{
    concurrency?: number;
    autoRelogin?: boolean;
    useProxyPool?: boolean;
  }>({});
  const [viewMode, setViewMode] = useState<"cards" | "table">(readViewMode);
  const [showBackTop, setShowBackTop] = useState(false);
  const [dockVisible, setDockVisible] = useState(false);

  const handleDockVisibleChange = (visible: boolean) => {
    setDockVisible(visible);
    onDockVisibleChange?.(visible);
  };

  useEffect(() => {
    const onScroll = () => {
      setShowBackTop(window.scrollY > 320);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  // Press Escape (outside inputs/modals) to quickly clear current selection
  useEffect(() => {
    if (selectedEmails.length === 0 || batchModal !== null) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)) {
        return;
      }
      if (document.querySelector('[role="dialog"]')) return;
      onChangeSelected([]);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedEmails.length, batchModal, onChangeSelected]);

  useEffect(() => {
    try {
      window.localStorage.setItem(VIEW_MODE_KEY, viewMode);
    } catch {}
  }, [viewMode]);

  const table = useAccountsTable({
    refreshSignal,
    selectedEmails,
    onChangeSelected,
    onToast,
  });

  // Apply smart folder filter requests coming from the left SpatialSidebar
  const applyPreset = table.applyFilterPreset;
  useEffect(() => {
    if (!externalFilterRequest) return;
    applyPreset(externalFilterRequest.preset);
  }, [externalFilterRequest, applyPreset]);

  useEffect(() => {
    onVisibleEmailsChange?.(table.items.map((x) => x.email));
  }, [table.items, onVisibleEmailsChange]);

  useEffect(() => {
    onStatsChange?.(table.stats);
  }, [table.stats, onStatsChange]);

  useEffect(() => {
    onActiveFiltersChange?.({
      group: table.filters.group,
      accountType: table.filters.accountType,
      stage: table.filters.stage,
      mfa: table.filters.mfa,
      phone: table.filters.phone,
      iq: table.filters.iq,
      promo: table.filters.promo,
      rt: table.filters.rt,
      timeRange: table.filters.timeRange,
      search: table.filters.search,
    });
  }, [
    table.filters.group,
    table.filters.accountType,
    table.filters.stage,
    table.filters.mfa,
    table.filters.phone,
    table.filters.iq,
    table.filters.promo,
    table.filters.rt,
    table.filters.timeRange,
    table.filters.search,
    onActiveFiltersChange,
  ]);

  const handleConfirmDelete = async () => {
    if (selectedEmails.length === 0) return;
    try {
      const res = await api.batchDelete(selectedEmails);
      onToast(`已删除 ${res.deleted} 个账号`);
      onChangeSelected([]);
      table.load();
    } catch (e) {
      onToast(String(e), "err");
      throw e;
    }
  };

  const handleConfirmGroup = async (target: string) => {
    if (selectedEmails.length === 0) return;
    try {
      const res = await api.batchGroup(selectedEmails, target);
      onToast(`已将 ${res.updated} 个账号移入分组「${res.group}」`);
      table.load();
    } catch (e) {
      onToast(String(e), "err");
      throw e;
    }
  };

  const handleConfirmNotes = async (note: string, append: boolean) => {
    if (selectedEmails.length === 0) return;
    try {
      const res = await api.batchNotes(selectedEmails, note, append);
      onToast(
        note
          ? `已为 ${res.updated} 个账号${append ? "追加" : "设置"}备注「${note}」`
          : `已清空 ${res.updated} 个账号的备注`,
      );
      table.load();
    } catch (e) {
      onToast(String(e), "err");
      throw e;
    }
  };

  const handleConfirmPromo = (cfg: BatchPromoSubmitConfig) => {
    if (selectedEmails.length === 0) return;
    onRunTask("promo_check", selectedEmails, {
      concurrency: cfg.concurrency,
      auto_relogin: cfg.auto_relogin,
      coupons: cfg.coupons,
      custom_coupons: cfg.custom_coupons,
      include_v4: cfg.include_v4,
      only_unchecked: cfg.only_unchecked,
      skip_if_checked_within_hours: cfg.skip_if_checked_within_hours,
      merge_promos: cfg.merge_promos,
      use_proxy_pool: cfg.use_proxy_pool,
    });
  };

  return (
    <div className="space-y-3.5 pb-28">
      <AccountKpiBar stats={table.stats} filters={table.filters} onSelectView={table.selectKpiView} />

      <AccountFilterBar
        filters={table.filters}
        groups={table.groups}
        loading={table.loading}
        hasActiveFilters={table.hasActiveFilters}
        onSearchInputChange={table.setSearchInput}
        onGroupChange={table.setGroup}
        onAccountTypeChange={table.setAccountType}
        onStageChange={table.setStage}
        onMfaChange={table.setMfa}
        onPhoneChange={table.setPhone}
        onIqChange={table.setIq}
        onPromoChange={table.setPromo}
        onRtChange={table.setRt}
        onTimeRangeChange={table.setTimeRange}
        onApplyPreset={table.applyFilterPreset}
        onResetAll={table.resetAllFilters}
        onOpenImport={onOpenImport}
        onOpenExport={onOpenExport}
        onRefresh={table.load}
        viewMode={viewMode}
        onChangeViewMode={setViewMode}
        onToast={onToast}
      />

      <AccountBatchBar
        selectedEmails={selectedEmails}
        total={table.total}
        selectingAll={table.selectingAll}
        onSelectAllMatching={table.selectAllMatching}
        onClearSelected={() => onChangeSelected([])}
        onBatchGroup={() => setBatchModal("group")}
        onBatchNotes={() => setBatchModal("notes")}
        onBatchDelete={() => setBatchModal("delete")}
        onBatchPromo={(defaults) => {
          setPromoModalDefaults(defaults);
          setBatchModal("promo");
        }}
        onRunTask={onRunTask}
        onGoPipeline={onGoPipeline}
        onDockVisibleChange={handleDockVisibleChange}
        onToast={onToast}
      />

      <Suspense fallback={<AccountsViewSkeleton mode={viewMode} />}>
        {viewMode === "cards" ? (
          <LazyAccountsCardGrid
            items={table.items}
            loading={table.loading}
            total={table.total}
            page={table.filters.page}
            pageSize={table.filters.pageSize}
            totalPages={table.totalPages}
            sortBy={table.filters.sortBy}
            sortDir={table.filters.sortDir}
            selectedSet={table.selectedSet}
            onToggleSort={table.toggleSort}
            onToggleAllOnPage={table.toggleAllOnPage}
            onToggleOne={table.toggleOne}
            onInspectAccount={onInspectAccount}
            onPageChange={table.setPage}
            onPageSizeChange={table.setPageSize}
            onToast={onToast}
          />
        ) : (
          <LazyAccountsTable
            items={table.items}
            loading={table.loading}
            total={table.total}
            page={table.filters.page}
            pageSize={table.filters.pageSize}
            totalPages={table.totalPages}
            sortBy={table.filters.sortBy}
            sortDir={table.filters.sortDir}
            selectedSet={table.selectedSet}
            onToggleSort={table.toggleSort}
            onToggleAllOnPage={table.toggleAllOnPage}
            onToggleOne={table.toggleOne}
            onInspectAccount={onInspectAccount}
            onPageChange={table.setPage}
            onPageSizeChange={table.setPageSize}
            onToast={onToast}
          />
        )}
      </Suspense>

      {showBackTop &&
        (() => {
          const btn = (
            <button
              type="button"
              onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
              title="回到顶部"
              className={`fixed right-5 z-30 inline-flex h-10 w-10 items-center justify-center rounded-full border border-indigo-200/80 bg-white/90 text-indigo-600 shadow-lg backdrop-blur-md transition hover:-translate-y-0.5 hover:bg-indigo-600 hover:text-white ${
                dockVisible ? "bottom-20" : "bottom-6"
              }`}
            >
              <ArrowUp className="h-4 w-4" />
            </button>
          );
          return typeof document !== "undefined" ? createPortal(btn, document.body) : btn;
        })()}

      {batchModal !== null && (
        <Suspense fallback={null}>
          <LazyAccountBatchModals
            kind={batchModal}
            selectedEmails={selectedEmails}
            groups={table.groups}
            promoDefaults={promoModalDefaults}
            onClose={() => setBatchModal(null)}
            onConfirmGroup={handleConfirmGroup}
            onConfirmNotes={handleConfirmNotes}
            onConfirmDelete={handleConfirmDelete}
            onConfirmPromo={handleConfirmPromo}
          />
        </Suspense>
      )}
    </div>
  );
});
