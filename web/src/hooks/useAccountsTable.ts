import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, isAbortError } from "../api/client";
import type { AccountsQueryResponse } from "../types";

export interface AccountFilterState {
  group: string;
  accountType: string;
  stage: string;
  mfa: string;
  phone: string;
  iq: string;
  promo: string;
  rt: string;
  timeRange: string;
  searchInput: string;
  search: string;
  sortBy: string;
  sortDir: "asc" | "desc";
  page: number;
  pageSize: number;
}

export interface FilterPresetValues {
  group?: string;
  accountType?: string;
  stage?: string;
  mfa?: string;
  phone?: string;
  iq?: string;
  promo?: string;
  rt?: string;
  timeRange?: string;
  search?: string;
  sortBy?: string;
  sortDir?: "asc" | "desc";
}

interface UseAccountsTableOptions {
  refreshSignal: number;
  selectedEmails: string[];
  onChangeSelected: (emails: string[]) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

const SESSION_FILTERS_KEY = "workbench_accounts_filters_v1";

interface PersistedFilters {
  group?: string;
  accountType?: string;
  stage?: string;
  mfa?: string;
  phone?: string;
  iq?: string;
  promo?: string;
  rt?: string;
  timeRange?: string;
  search?: string;
  sortBy?: string;
  sortDir?: "asc" | "desc";
  pageSize?: number;
}

function readSessionFilters(): PersistedFilters {
  try {
    const raw = window.sessionStorage.getItem(SESSION_FILTERS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as PersistedFilters;
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

export function useAccountsTable({
  refreshSignal,
  selectedEmails,
  onChangeSelected,
  onToast,
}: UseAccountsTableOptions) {
  const initRef = useRef<PersistedFilters | null>(null);
  if (initRef.current === null) {
    initRef.current = readSessionFilters();
  }
  const init = initRef.current;

  const [data, setData] = useState<AccountsQueryResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [selectingAll, setSelectingAll] = useState(false);
  const lastClickedEmailRef = useRef<string | null>(null);
  const loadAbortRef = useRef<AbortController | null>(null);
  const loadSeqRef = useRef(0);
  const selectAbortRef = useRef<AbortController | null>(null);
  const selectSeqRef = useRef(0);

  const [group, setGroup] = useState(init.group || "");
  const [accountType, setAccountType] = useState(init.accountType || "");
  const [stage, setStage] = useState(init.stage || "");
  const [mfa, setMfa] = useState(init.mfa || "");
  const [phone, setPhone] = useState(init.phone || "");
  const [iq, setIq] = useState(init.iq || "");
  const [promo, setPromo] = useState(init.promo || "");
  const [rt, setRt] = useState(init.rt || "");
  const [timeRange, setTimeRange] = useState(init.timeRange || "");
  const [searchInput, setSearchInput] = useState(init.search || "");
  const [search, setSearch] = useState(init.search || "");
  const [sortBy, setSortBy] = useState(init.sortBy || "updated_at");
  const [sortDir, setSortDir] = useState<"asc" | "desc">(init.sortDir === "asc" ? "asc" : "desc");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(
    init.pageSize && [50, 100, 200, 500].includes(init.pageSize) ? init.pageSize : 100,
  );

  // Sync active filters/sort/pageSize to sessionStorage so page refreshes preserve context
  useEffect(() => {
    try {
      window.sessionStorage.setItem(
        SESSION_FILTERS_KEY,
        JSON.stringify({
          group,
          accountType,
          stage,
          mfa,
          phone,
          iq,
          promo,
          rt,
          timeRange,
          search,
          sortBy,
          sortDir,
          pageSize,
        }),
      );
    } catch {}
  }, [group, accountType, stage, mfa, phone, iq, promo, rt, timeRange, search, sortBy, sortDir, pageSize]);

  // Debounce search input by 250ms to prevent firing redundant queries per keystroke
  const firstSearchEffectRef = useRef(true);
  const searchRef = useRef(search);
  searchRef.current = search;
  useEffect(() => {
    if (firstSearchEffectRef.current) {
      firstSearchEffectRef.current = false;
      return;
    }
    const t = window.setTimeout(() => {
      const changed = searchRef.current !== searchInput;
      setSearch(searchInput);
      setPage(1);
      if (changed) {
        selectAbortRef.current?.abort();
        onChangeSelected([]);
      }
    }, 250);
    return () => window.clearTimeout(t);
  }, [searchInput, onChangeSelected]);

  const activeFilterParams = useMemo(
    () => ({
      group,
      account_type: accountType,
      stage,
      mfa,
      phone,
      iq,
      promo,
      rt,
      time_range: timeRange,
      search,
      sort_by: sortBy,
      sort_dir: sortDir,
    }),
    [group, accountType, stage, mfa, phone, iq, promo, rt, timeRange, search, sortBy, sortDir],
  );

  const load = useCallback(() => {
    loadAbortRef.current?.abort();
    const ac = new AbortController();
    loadAbortRef.current = ac;
    const seq = ++loadSeqRef.current;

    setLoading(true);
    api
      .queryAccounts(
        {
          ...activeFilterParams,
          page,
          page_size: pageSize,
        },
        ac.signal,
      )
      .then((res) => {
        if (seq !== loadSeqRef.current) return;
        setData(res);
      })
      .catch((e) => {
        if (seq !== loadSeqRef.current || isAbortError(e)) return;
        onToast(String(e), "err");
      })
      .finally(() => {
        if (seq === loadSeqRef.current) {
          setLoading(false);
        }
      });
  }, [activeFilterParams, page, pageSize, onToast]);

  useEffect(() => {
    load();
  }, [load, refreshSignal]);

  useEffect(() => {
    return () => {
      loadAbortRef.current?.abort();
      selectAbortRef.current?.abort();
    };
  }, []);

  const items = data?.items || [];
  const total = data?.total || 0;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const stats = data?.stats;
  const groups = data?.groups || [];
  const selectedSet = useMemo(() => new Set(selectedEmails), [selectedEmails]);

  // Auto-clamp page when deletions or narrower filters shrink totalPages below current page
  useEffect(() => {
    if (data && page > totalPages) {
      setPage(totalPages);
    }
  }, [data, page, totalPages]);

  const toggleSort = useCallback(
    (col: string) => {
      if (sortBy === col) {
        setSortDir((d) => (d === "desc" ? "asc" : "desc"));
      } else {
        setSortBy(col);
        setSortDir(col === "email" || col === "group" || col === "status" || col === "plan_exp" ? "asc" : "desc");
      }
      setPage(1);
    },
    [sortBy],
  );

  const selectAllMatching = useCallback(async () => {
    if (total === 0) return;
    selectAbortRef.current?.abort();
    const ac = new AbortController();
    selectAbortRef.current = ac;
    const seq = ++selectSeqRef.current;

    setSelectingAll(true);
    try {
      const res = await api.listMatchingEmails(activeFilterParams, ac.signal);
      if (seq !== selectSeqRef.current) return;
      onChangeSelected(res.emails);
      onToast(`已跨页全选当前筛选的全部 ${res.total} 个账号`);
    } catch (e) {
      if (seq !== selectSeqRef.current || isAbortError(e)) return;
      onToast(String(e), "err");
    } finally {
      if (seq === selectSeqRef.current) {
        setSelectingAll(false);
      }
    }
  }, [activeFilterParams, onChangeSelected, onToast, total]);

  const toggleAllOnPage = useCallback(() => {
    const pageEmails = items.map((x) => x.email);
    const allSelected = pageEmails.length > 0 && pageEmails.every((e) => selectedSet.has(e));
    if (allSelected) {
      onChangeSelected(selectedEmails.filter((e) => !pageEmails.includes(e)));
    } else {
      const merged = new Set(selectedEmails);
      pageEmails.forEach((e) => merged.add(e));
      onChangeSelected(Array.from(merged));
    }
  }, [items, onChangeSelected, selectedEmails, selectedSet]);

  const toggleOne = useCallback(
    (email: string, shiftKey = false) => {
      if (shiftKey && lastClickedEmailRef.current) {
        const startIdx = items.findIndex((x) => x.email === lastClickedEmailRef.current);
        const endIdx = items.findIndex((x) => x.email === email);
        if (startIdx !== -1 && endIdx !== -1) {
          const [lo, hi] = startIdx <= endIdx ? [startIdx, endIdx] : [endIdx, startIdx];
          const rangeEmails = items.slice(lo, hi + 1).map((x) => x.email);
          const shouldSelect = !selectedSet.has(email);
          const merged = new Set(selectedEmails);
          for (const em of rangeEmails) {
            if (shouldSelect) merged.add(em);
            else merged.delete(em);
          }
          onChangeSelected(Array.from(merged));
          lastClickedEmailRef.current = email;
          return;
        }
      }
      lastClickedEmailRef.current = email;
      if (selectedSet.has(email)) {
        onChangeSelected(selectedEmails.filter((e) => e !== email));
      } else {
        onChangeSelected([...selectedEmails, email]);
      }
    },
    [items, onChangeSelected, selectedEmails, selectedSet],
  );

  const applyFilterPreset = useCallback(
    (next: FilterPresetValues) => {
      selectAbortRef.current?.abort();
      setGroup(next.group || "");
      setAccountType(next.accountType || "");
      setStage(next.stage || "");
      setMfa(next.mfa || "");
      setPhone(next.phone || "");
      setIq(next.iq || "");
      setPromo(next.promo || "");
      setRt(next.rt || "");
      setTimeRange(next.timeRange || "");
      setSearchInput(next.search || "");
      setSearch(next.search || "");
      if (next.sortBy) {
        setSortBy(next.sortBy);
        setSortDir(next.sortDir || (next.sortBy === "plan_exp" ? "asc" : "desc"));
      }
      setPage(1);
      onChangeSelected([]);
    },
    [onChangeSelected],
  );

  const selectKpiView = useCallback(
    (next: { stage?: string; mfa?: string; phone?: string; iq?: string; promo?: string; accountType?: string }) => {
      applyFilterPreset(next);
    },
    [applyFilterPreset],
  );

  const resetAllFilters = useCallback(() => {
    applyFilterPreset({});
  }, [applyFilterPreset]);

  const hasActiveFilters = Boolean(
    group || accountType || stage || mfa || phone || iq || promo || rt || timeRange || search,
  );

  return {
    data,
    items,
    total,
    totalPages,
    stats,
    groups,
    loading,
    selectingAll,
    selectedSet,
    hasActiveFilters,
    filters: {
      group,
      accountType,
      stage,
      mfa,
      phone,
      iq,
      promo,
      rt,
      timeRange,
      searchInput,
      search,
      sortBy,
      sortDir,
      page,
      pageSize,
    },
    setGroup: (v: string) => {
      selectAbortRef.current?.abort();
      setGroup(v);
      setPage(1);
      onChangeSelected([]);
    },
    setAccountType: (v: string) => {
      selectAbortRef.current?.abort();
      setAccountType(v);
      setPage(1);
      onChangeSelected([]);
    },
    setStage: (v: string) => {
      selectAbortRef.current?.abort();
      setStage(v);
      setPage(1);
      onChangeSelected([]);
    },
    setMfa: (v: string) => {
      selectAbortRef.current?.abort();
      setMfa(v);
      setPage(1);
      onChangeSelected([]);
    },
    setPhone: (v: string) => {
      selectAbortRef.current?.abort();
      setPhone(v);
      setPage(1);
      onChangeSelected([]);
    },
    setIq: (v: string) => {
      selectAbortRef.current?.abort();
      setIq(v);
      setPage(1);
      onChangeSelected([]);
    },
    setPromo: (v: string) => {
      selectAbortRef.current?.abort();
      setPromo(v);
      setPage(1);
      onChangeSelected([]);
    },
    setRt: (v: string) => {
      selectAbortRef.current?.abort();
      setRt(v);
      setPage(1);
      onChangeSelected([]);
    },
    setTimeRange: (v: string) => {
      selectAbortRef.current?.abort();
      setTimeRange(v);
      setPage(1);
      onChangeSelected([]);
    },
    setSearchInput,
    setPage,
    setPageSize: (size: number) => {
      setPageSize(size);
      setPage(1);
    },
    load,
    toggleSort,
    selectAllMatching,
    toggleAllOnPage,
    toggleOne,
    applyFilterPreset,
    selectKpiView,
    resetAllFilters,
  };
}
