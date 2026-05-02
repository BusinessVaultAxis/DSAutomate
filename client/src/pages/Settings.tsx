import { useCallback, useEffect, useState } from "react";
import { Layout } from "@/components/Layout";
import { ClipboardCheck, Copy, Loader2, Plus, RefreshCw, Trash2 } from "lucide-react";

// ─── Section wrapper (same style as Hub) ─────────────────────────────────────

function Section({
  title,
  badge,
  children,
  loading,
  action,
}: {
  title: string;
  badge?: string | number;
  children: React.ReactNode;
  loading?: boolean;
  action?: React.ReactNode;
}) {
  return (
    <div className="bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden">
      <div className="px-5 py-3.5 border-b border-slate-200 flex items-center gap-2">
        <span className="font-semibold text-slate-900 text-sm">{title}</span>
        {badge != null && (
          <span className="ml-1 px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 text-xs font-medium">{badge}</span>
        )}
        {loading && <Loader2 className="h-4 w-4 animate-spin text-slate-400" />}
        {action && <div className="ml-auto">{action}</div>}
      </div>
      {children}
    </div>
  );
}

export default function Settings() {
  const [diagData, setDiagData] = useState<any>(null);
  const [settingsData, setSettingsData] = useState<any>(null);
  const [settingsSaving, setSettingsSaving] = useState(false);
  const [syncRunning, setSyncRunning] = useState(false);
  const [debugState, setDebugState] = useState<"idle" | "loading" | "copied" | "fallback">("idle");
  const [debugText, setDebugText] = useState("");
  const [credits, setCredits] = useState<{ remaining: number | null; loading: boolean; error: boolean }>({
    remaining: null,
    loading: false,
    error: false,
  });

  const fetchDiagnostics = useCallback(async () => {
    try {
      const r = await fetch("/api/diagnostics");
      setDiagData(await r.json());
    } catch {}
  }, []);

  const fetchSettings = useCallback(async () => {
    try {
      const r = await fetch("/api/settings");
      setSettingsData(await r.json());
    } catch {}
  }, []);

  const fetchCredits = useCallback(async (force = false) => {
    setCredits((c) => ({ ...c, loading: true, error: false }));
    try {
      const r = await fetch(`/api/settings/scraper-credits${force ? "?refresh=1" : ""}`);
      const data = await r.json();
      if (data && typeof data.remaining === "number") {
        setCredits({ remaining: data.remaining, loading: false, error: false });
      } else {
        setCredits({ remaining: null, loading: false, error: true });
      }
    } catch {
      setCredits({ remaining: null, loading: false, error: true });
    }
  }, []);

  useEffect(() => {
    fetchDiagnostics();
    fetchSettings();
  }, [fetchDiagnostics, fetchSettings]);

  useEffect(() => {
    if (diagData?.scraper_api_configured && credits.remaining === null && !credits.loading && !credits.error) {
      fetchCredits(false);
    }
  }, [diagData?.scraper_api_configured, credits.remaining, credits.loading, credits.error, fetchCredits]);

  return (
    <Layout>
      <div className="p-6 space-y-5 max-w-screen-xl">
        {/* Header */}
        <div className="flex items-center justify-between">
          <div>
            <div className="text-xs text-slate-500 font-medium uppercase tracking-wider">Settings</div>
            <h1 className="text-xl font-semibold text-slate-900 mt-0.5">Configuration &amp; Diagnostics</h1>
          </div>
          <button
            onClick={async () => {
              setDebugState("loading");
              try {
                const r = await fetch("/api/debug-report");
                const text = await r.text();
                try {
                  await navigator.clipboard.writeText(text);
                  setDebugState("copied");
                  setTimeout(() => setDebugState("idle"), 2000);
                } catch {
                  setDebugText(text);
                  setDebugState("fallback");
                }
              } catch {
                setDebugState("idle");
              }
            }}
            disabled={debugState === "loading"}
            className="flex items-center gap-2 px-4 py-2.5 rounded-xl bg-amber-500 text-white text-sm font-medium hover:bg-amber-600 disabled:opacity-60 transition-colors"
          >
            {debugState === "loading" ? (
              <><Loader2 className="h-4 w-4 animate-spin" /> Gathering debug info...</>
            ) : debugState === "copied" ? (
              <><ClipboardCheck className="h-4 w-4" /> Copied!</>
            ) : (
              <><Copy className="h-4 w-4" /> Copy Debug Info</>
            )}
          </button>
        </div>

        {/* Debug text fallback modal */}
        {debugState === "fallback" && (
          <div className="fixed inset-0 z-50 flex items-center justify-center" onClick={() => setDebugState("idle")}>
            <div className="absolute inset-0 bg-black/40" />
            <div className="relative bg-white rounded-2xl shadow-2xl w-full max-w-2xl mx-4 p-5 z-10 space-y-3" onClick={(e) => e.stopPropagation()}>
              <div className="flex items-center justify-between">
                <span className="text-sm font-semibold text-slate-900">Debug Report — Copy Manually</span>
                <button onClick={() => setDebugState("idle")} className="text-slate-400 hover:text-slate-600 text-lg">&times;</button>
              </div>
              <textarea
                readOnly
                className="w-full h-96 text-xs font-mono text-slate-900 bg-slate-50 border border-slate-200 rounded-lg p-3 focus:outline-none"
                value={debugText}
                onFocus={(e) => e.target.select()}
              />
            </div>
          </div>
        )}

        {!settingsData ? (
          <div className="py-12 text-center text-slate-500 text-sm flex items-center justify-center gap-2">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading settings…
          </div>
        ) : (
          <div className="space-y-4">
            {/* Pricing */}
            <Section title="Pricing">
              <div className="p-5 space-y-4">
                {[
                  { key: "margin_under_200", label: "Margin under $200", suffix: "" },
                  { key: "margin_over_200", label: "Margin over $200", suffix: "" },
                  { key: "ebay_fee_pct", label: "eBay fee %", suffix: "" },
                  { key: "default_promoted_rate", label: "Promoted rate", suffix: "" },
                ].map(({ key, label }) => (
                  <div key={key} className="flex items-center gap-4">
                    <label className="text-sm text-slate-700 w-40">{label}</label>
                    <input
                      type="number"
                      step="0.01"
                      className="w-28 text-sm text-slate-900 border border-slate-300 rounded-lg px-3 py-1.5 focus:outline-none focus:ring-2 focus:ring-slate-900/20"
                      value={settingsData[key] ?? ""}
                      onChange={(e) => setSettingsData((prev: any) => ({ ...prev, [key]: e.target.value }))}
                    />
                    <span className="text-xs text-slate-400">
                      {parseFloat(settingsData[key]) > 0 ? `${(parseFloat(settingsData[key]) * 100).toFixed(1)}%` : ""}
                    </span>
                  </div>
                ))}
                <button
                  className="mt-2 px-4 py-2 rounded-lg bg-slate-900 text-white text-sm font-medium hover:bg-slate-700 disabled:opacity-50"
                  disabled={settingsSaving}
                  onClick={async () => {
                    setSettingsSaving(true);
                    try {
                      const r = await fetch("/api/settings", {
                        method: "PUT",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(settingsData),
                      });
                      if (r.ok) setSettingsData(await r.json());
                    } catch {}
                    finally { setSettingsSaving(false); }
                  }}
                >
                  {settingsSaving ? "Saving..." : "Save Settings"}
                </button>
              </div>
            </Section>

            {/* Integrations */}
            <Section title="Integrations">
              <div className="p-5 space-y-4">
                <div className="flex items-center gap-3">
                  <div className={`h-2.5 w-2.5 rounded-full ${diagData?.scraper_api_configured ? "bg-emerald-500" : "bg-amber-500"}`} />
                  <div>
                    <div className="text-sm font-medium text-slate-900">ScraperAPI</div>
                    <div className="text-xs text-slate-500">
                      {diagData?.scraper_api_configured
                        ? `Connected${diagData?.scraper_api_key_prefix ? ` (${diagData.scraper_api_key_prefix})` : ""} — Amazon, Walmart, Alibaba, Etsy scraping enabled`
                        : "Not configured — set SCRAPER_API_KEY in .env. Free 1000 credits/month at scraperapi.com"}
                    </div>
                    {diagData?.scraper_api_configured && (
                      <div className="text-xs text-slate-500 mt-0.5">
                        {credits.loading
                          ? "checking..."
                          : credits.error || credits.remaining === null
                          ? "credits unavailable"
                          : `${credits.remaining.toLocaleString()} credits remaining`}
                        {" · "}
                        <button
                          type="button"
                          onClick={() => fetchCredits(true)}
                          className="text-slate-700 hover:text-slate-900 underline underline-offset-2"
                        >
                          Refresh
                        </button>
                      </div>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  <div className={`h-2.5 w-2.5 rounded-full ${diagData?.remove_bg_configured ? "bg-emerald-500" : "bg-amber-500"}`} />
                  <div>
                    <div className="text-sm font-medium text-slate-900">Remove.bg</div>
                    <div className="text-xs text-slate-500">
                      {diagData?.remove_bg_configured
                        ? "Configured — background removal available"
                        : "Not configured — set REMOVE_BG_API_KEY in .env. Free 50 images/month at remove.bg/api"}
                    </div>
                  </div>
                </div>
              </div>
            </Section>

            {/* Monitor */}
            <Section title="Monitor">
              <div className="p-5 space-y-4">
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <div className="text-sm font-medium text-slate-900">Automatic Monitoring</div>
                    <div className="text-xs text-slate-500 mt-0.5">
                      Turn off when away to preserve ScraperAPI credits.
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={!!settingsData.monitoring_enabled}
                    aria-label="Automatic Monitoring"
                    onClick={async () => {
                      const next = { ...settingsData, monitoring_enabled: !settingsData.monitoring_enabled };
                      setSettingsData(next);
                      try {
                        const r = await fetch("/api/settings", {
                          method: "PUT",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify(next),
                        });
                        if (r.ok) setSettingsData(await r.json());
                      } catch {}
                    }}
                    className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors focus:outline-none focus:ring-2 focus:ring-slate-900/20 ${
                      settingsData.monitoring_enabled ? "bg-emerald-500" : "bg-slate-300"
                    }`}
                  >
                    <span
                      className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                        settingsData.monitoring_enabled ? "translate-x-5" : "translate-x-0.5"
                      }`}
                    />
                  </button>
                </div>
                <div className="flex items-center gap-4">
                  <label className="text-sm text-slate-700 w-40">Check interval (hours)</label>
                  <input
                    type="number"
                    step="1"
                    className="w-28 text-sm text-slate-900 border border-slate-300 rounded-lg px-3 py-1.5 focus:outline-none focus:ring-2 focus:ring-slate-900/20"
                    value={settingsData.monitor_interval_hours ?? 24}
                    onChange={(e) => setSettingsData((prev: any) => ({ ...prev, monitor_interval_hours: e.target.value }))}
                  />
                </div>
                <button
                  className="text-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                  onClick={async () => {
                    await fetch("/api/monitor/run", { method: "POST" });
                  }}
                >
                  Run Monitor Check Now
                </button>
              </div>
            </Section>

            {/* Diagnostics — status cards + DB counts + SKU Sync table */}
            <div className="grid md:grid-cols-3 gap-4">
              {[
                {
                  label: "eBay",
                  ok: diagData?.ebay_connected,
                  okText: "Connected",
                  failText: "Not connected — go to Hub header to reconnect",
                },
                {
                  label: "ScraperAPI",
                  ok: diagData?.scraper_api_configured,
                  okText: "Connected",
                  failText: "Not set — add SCRAPER_API_KEY to .env (free at scraperapi.com)",
                },
                {
                  label: "Remove.bg",
                  ok: diagData?.remove_bg_configured,
                  okText: "Configured",
                  failText: "Not set — add REMOVE_BG_API_KEY to .env (free at remove.bg/api)",
                },
              ].map((card) => (
                <div key={card.label} className="bg-white border border-slate-200 rounded-xl p-4">
                  <div className="text-xs text-slate-500 font-medium uppercase tracking-wider">{card.label}</div>
                  <div className={`mt-1 text-sm font-medium flex items-center gap-1.5 ${card.ok ? "text-emerald-700" : "text-amber-600"}`}>
                    <div className={`h-2 w-2 rounded-full ${card.ok ? "bg-emerald-500" : "bg-amber-500"}`} />
                    {card.ok ? card.okText : card.failText}
                  </div>
                </div>
              ))}
            </div>

            <div className="grid md:grid-cols-3 gap-4">
              {[
                { label: "Products Analyzed", value: diagData?.db?.products ?? "—" },
                { label: "Listings Published", value: diagData?.db?.published_listings ?? "—" },
                { label: "Monitor Entries", value: diagData?.db?.monitor_total ?? "—" },
              ].map((c) => (
                <div key={c.label} className="bg-white border border-slate-200 rounded-xl p-4">
                  <div className="text-xs text-slate-500 font-medium uppercase tracking-wider">{c.label}</div>
                  <div className="text-xl font-semibold text-slate-900 mt-1">{c.value}</div>
                </div>
              ))}
            </div>

            <Section
              title="SKU Sync"
              badge={`${diagData?.db?.monitor_bound ?? 0} of ${diagData?.db?.monitor_total ?? 0} bound`}
              action={
                <div className="flex items-center gap-2">
                  <button
                    onClick={() => navigator.clipboard.writeText(JSON.stringify(diagData, null, 2))}
                    className="text-xs px-3 py-1.5 rounded-lg border border-slate-200 text-slate-600 bg-white hover:bg-slate-50 flex items-center gap-1.5"
                  >
                    <Copy className="h-3.5 w-3.5" /> Copy Diagnostics
                  </button>
                  <button
                    onClick={async () => {
                      setSyncRunning(true);
                      try {
                        await fetch("/api/admin/sync-skus", { method: "POST" });
                        await fetchDiagnostics();
                      } catch {}
                      finally { setSyncRunning(false); }
                    }}
                    disabled={syncRunning}
                    className="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    {syncRunning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                    Run Sync Now
                  </button>
                </div>
              }
            >
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="bg-slate-50 text-xs text-slate-500 font-medium">
                      <th className="px-4 py-3 text-left">SKU</th>
                      <th className="px-4 py-3 text-left">eBay Item ID</th>
                      <th className="px-4 py-3 text-center">Stock Status</th>
                      <th className="px-4 py-3 text-right">Last Checked</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(diagData?.monitor_rows || []).map((r: any) => {
                      const bound = !!r.ebay_listing_id;
                      const statusColor = r.last_status === "in_stock"
                        ? "text-emerald-700 bg-emerald-50"
                        : r.last_status === "low_stock"
                        ? "text-amber-700 bg-amber-50"
                        : r.last_status === "check_failed"
                        ? "text-slate-500 bg-slate-100"
                        : r.last_status === "out_of_stock"
                        ? "text-red-700 bg-red-50"
                        : "text-slate-400 bg-slate-50";
                      return (
                        <tr key={r.sku} className="border-t border-slate-100">
                          <td className="px-4 py-2.5 font-medium text-slate-900">{r.sku}</td>
                          <td className={`px-4 py-2.5 ${bound ? "text-slate-700" : "text-red-500 font-medium"}`}>
                            {bound ? r.ebay_listing_id : "UNBOUND"}
                          </td>
                          <td className="px-4 py-2.5 text-center">
                            <span className={`inline-flex px-2 py-0.5 rounded-full text-xs font-medium ${statusColor}`}>
                              {r.last_status || "unknown"}
                            </span>
                          </td>
                          <td className="px-4 py-2.5 text-right text-xs text-slate-500">
                            {r.last_checked ? new Date(r.last_checked * 1000).toLocaleString() : "—"}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </Section>

            {/* SKU Prefix Rules */}
            <Section title="SKU Prefix Rules">
              <div className="p-5 space-y-3">
                <p className="text-xs text-slate-500 mb-2">
                  Map 3-letter SKU prefixes to product type keywords. New products analyzed will be auto-assigned the matching prefix.
                  <br />
                  <span className="text-slate-400">For a tech store: CAM=camera,dashcam | HDP=headphones,headset | SPK=speaker | MIC=microphone,mic | CHG=charger</span>
                </p>
                <table className="w-full text-sm">
                  <thead>
                    <tr className="bg-slate-50 text-xs text-slate-500 font-medium">
                      <th className="px-3 py-2 text-left w-28">Prefix</th>
                      <th className="px-3 py-2 text-left">Keywords (comma-separated)</th>
                      <th className="px-3 py-2 w-16"></th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(settingsData.sku_prefix_map || {}).map(([prefix, keywords]) => (
                      <tr key={prefix} className="border-t border-slate-100">
                        <td className="px-3 py-2">
                          <input
                            type="text"
                            maxLength={4}
                            className="w-20 text-sm text-slate-900 border border-slate-300 rounded px-2 py-1 uppercase font-mono"
                            value={prefix}
                            onChange={(e) => {
                              const newMap = { ...settingsData.sku_prefix_map };
                              const val = newMap[prefix];
                              delete newMap[prefix];
                              newMap[e.target.value.toUpperCase()] = val;
                              setSettingsData((prev: any) => ({ ...prev, sku_prefix_map: newMap }));
                            }}
                          />
                        </td>
                        <td className="px-3 py-2">
                          <input
                            type="text"
                            className="w-full text-sm text-slate-900 border border-slate-300 rounded px-2 py-1"
                            value={Array.isArray(keywords) ? (keywords as string[]).join(", ") : String(keywords)}
                            onChange={(e) => {
                              const newMap = { ...settingsData.sku_prefix_map };
                              newMap[prefix] = e.target.value.split(",").map((s: string) => s.trim().toLowerCase()).filter(Boolean);
                              setSettingsData((prev: any) => ({ ...prev, sku_prefix_map: newMap }));
                            }}
                          />
                        </td>
                        <td className="px-3 py-2 text-center">
                          <button
                            onClick={() => {
                              const newMap = { ...settingsData.sku_prefix_map };
                              delete newMap[prefix];
                              setSettingsData((prev: any) => ({ ...prev, sku_prefix_map: newMap }));
                            }}
                            className="text-red-400 hover:text-red-600"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <button
                  onClick={() => {
                    const newMap = { ...settingsData.sku_prefix_map, "NEW": ["keyword"] };
                    setSettingsData((prev: any) => ({ ...prev, sku_prefix_map: newMap }));
                  }}
                  className="text-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 flex items-center gap-1.5"
                >
                  <Plus className="h-3.5 w-3.5" /> Add Row
                </button>
                <button
                  className="mt-2 px-4 py-2 rounded-lg bg-slate-900 text-white text-sm font-medium hover:bg-slate-700 disabled:opacity-50"
                  disabled={settingsSaving}
                  onClick={async () => {
                    setSettingsSaving(true);
                    try {
                      const r = await fetch("/api/settings", {
                        method: "PUT",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(settingsData),
                      });
                      if (r.ok) setSettingsData(await r.json());
                    } catch {}
                    finally { setSettingsSaving(false); }
                  }}
                >
                  {settingsSaving ? "Saving..." : "Save SKU Prefixes"}
                </button>
              </div>
            </Section>
          </div>
        )}
      </div>
    </Layout>
  );
}
