import { useState } from "react";
import { Activity, CheckCircle2, Trash2, XCircle } from "lucide-react";
import { api } from "../api/client";

interface ProxyCheckItem {
  proxy: string;
  success: boolean;
  ip?: string;
  country?: string;
  chatgpt_status?: number;
  stripe_status?: number;
  error?: string;
  failed_stage?: string;
}

interface Props {
  label: string;
  value: string;
  localProxy: string;
  checkStripe?: boolean;
  onChange: (nextValue: string) => void;
  onToast: (msg: string, tone?: "ok" | "err") => void;
}

function parseProxyLines(raw: string): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const line of String(raw || "").split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    if (!seen.has(trimmed)) {
      seen.add(trimmed);
      out.push(trimmed);
    }
  }
  return out;
}

function maskProxy(raw: string): string {
  return raw.replace(/:\/\/([^:@/\s]+):([^@/\s]+)@/g, "://$1:***@");
}

export function ProxyPoolTextarea({
  label,
  value,
  localProxy,
  checkStripe = false,
  onChange,
  onToast,
}: Props) {
  const [checking, setChecking] = useState(false);
  const [results, setResults] = useState<ProxyCheckItem[] | null>(null);
  const [showDetails, setShowDetails] = useState(false);

  const lines = parseProxyLines(value);
  const deadProxies = results ? results.filter((r) => !r.success) : [];
  const healthyCount = results ? results.filter((r) => r.success).length : 0;

  const handlePrecheck = async () => {
    if (lines.length === 0) {
      onToast("代理池为空，请先每行填写一个代理地址", "err");
      return;
    }
    setChecking(true);
    try {
      const res = await api.precheckProxies(lines, localProxy, Math.min(10, lines.length), checkStripe);
      const items: ProxyCheckItem[] = (res.items || []).map((item) => ({
        proxy: String(item.proxy || ""),
        success: Boolean(item.success),
        ip: String(item.ip || ""),
        country: String(item.country || ""),
        chatgpt_status: Number(item.chatgpt_status || 0),
        stripe_status: Number(item.stripe_status || 0),
        error: String(item.error || ""),
        failed_stage: String(item.failed_stage || ""),
      }));
      setResults(items);
      setShowDetails(items.some((x) => !x.success));
      const bad = items.length - res.healthy;
      onToast(
        `${label} 测活完成：可用 ${res.healthy}/${res.total}` + (bad > 0 ? `，失效 ${bad} 个（可一键剔除）` : "，全部健康"),
        bad > 0 && res.healthy === 0 ? "err" : "ok"
      );
    } catch (e) {
      onToast(String(e), "err");
    } finally {
      setChecking(false);
    }
  };

  const handlePruneDead = () => {
    if (!results || deadProxies.length === 0) return;
    const deadSet = new Set(deadProxies.map((d) => d.proxy));
    const keptLines = String(value || "")
      .split(/\r?\n/)
      .filter((line) => {
        const trimmed = line.trim();
        if (!trimmed) return false;
        return !deadSet.has(trimmed);
      });
    onChange(keptLines.join("\n"));
    setResults((prev) => (prev ? prev.filter((r) => r.success) : null));
    onToast(`已剔除 ${deadProxies.length} 个失效代理节点，记得点击「保存全部配置」生效`);
  };

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label className="font-medium text-slate-600">
          {label}（每行一个）
          {lines.length > 0 && (
            <span className="ml-1.5 font-mono text-[11px] font-normal text-slate-400">共 {lines.length} 个</span>
          )}
        </label>
        <div className="flex items-center gap-1.5">
          {results && (
            <button
              type="button"
              onClick={() => setShowDetails((v) => !v)}
              className="rounded-md bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-200"
            >
              可用 <b className="font-mono text-emerald-700">{healthyCount}</b>
              {deadProxies.length > 0 && (
                <>
                  {" / "}失效 <b className="font-mono text-rose-600">{deadProxies.length}</b>
                </>
              )}
              {showDetails ? " ▲" : " ▼"}
            </button>
          )}
          {deadProxies.length > 0 && (
            <button
              type="button"
              onClick={handlePruneDead}
              className="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700 hover:bg-rose-100"
            >
              <Trash2 className="h-3 w-3" /> 剔除失效 ({deadProxies.length})
            </button>
          )}
          <button
            type="button"
            disabled={checking || lines.length === 0}
            onClick={() => void handlePrecheck()}
            className="inline-flex items-center gap-1 rounded-md border border-sky-200 bg-sky-50 px-2 py-0.5 text-[11px] font-medium text-sky-700 hover:bg-sky-100 disabled:opacity-40"
          >
            <Activity className={`h-3 w-3 ${checking ? "animate-pulse" : ""}`} />
            {checking ? "并发测活中…" : "一键测活"}
          </button>
        </div>
      </div>
      <textarea
        rows={4}
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          if (results) setResults(null);
        }}
        placeholder="http://user:pass@host:port"
        className="w-full rounded-lg border border-slate-200 bg-slate-50 p-2.5 font-mono text-[11px] outline-none focus:border-indigo-500 focus:bg-white"
      />
      {results && showDetails && results.length > 0 && (
        <div className="max-h-36 overflow-y-auto rounded-lg border border-slate-200 bg-slate-50/80 divide-y divide-slate-100 text-[11px]">
          {results.map((item) => (
            <div key={item.proxy} className="flex items-center justify-between gap-2 px-2.5 py-1">
              <div className="flex items-center gap-1.5 min-w-0">
                {item.success ? (
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                ) : (
                  <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-500" />
                )}
                <span className="truncate font-mono text-slate-700" title={maskProxy(item.proxy)}>
                  {maskProxy(item.proxy)}
                </span>
              </div>
              <span
                className={`shrink-0 font-mono text-[10px] ${
                  item.success ? "text-emerald-700" : "text-rose-600"
                }`}
              >
                {item.success
                  ? `${item.country || "?"} ${item.ip || ""} CG=${item.chatgpt_status || 0}${
                      checkStripe ? ` ST=${item.stripe_status || 0}` : ""
                    }`.trim()
                  : `${item.failed_stage || "fail"} ${item.error || ""}`.slice(0, 40)}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
