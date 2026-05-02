import React, { useEffect, useState, useCallback, useRef } from "react";
import { Layout } from "@/components/Layout";
import {
  RefreshCw, Package, ShoppingCart, TrendingUp, AlertTriangle,
  Loader2, X, ExternalLink, ChevronDown, ChevronUp,
  BarChart2, DollarSign, Edit2, Check, Store, Activity,
  Eye, MousePointerClick, Repeat, CheckCircle2, Plus, PauseCircle, PlayCircle,
} from "lucide-react";

// ─── Types ───────────────────────────────────────────────────────────────────

type Offer = {
  offerId?: string;
  sku?: string;
  listingId?: string;
  status?: string;
  price?: { value?: string; currency?: string };
  availableQuantity?: number;
  title?: string;
  categoryId?: string;
  promotionIds?: string[];
  listingDescription?: string;
};

type Order = {
  orderId?: string;
  orderFulfillmentStatus?: string;
  creationDate?: string;
  totalFeeBasisAmount?: { value?: string; currency?: string };
  pricingSummary?: { total?: { value?: string; currency?: string } };
  lineItems?: Array<{ title?: string; quantity?: number; lineItemId?: string }>;
  fulfillmentStartInstructions?: Array<{ shippingStep?: { shipTo?: { fullName?: string } } }>;
};

type Campaign = {
  campaignId?: string;
  campaignName?: string;
  campaignStatus?: string;
  startDate?: string;
  endDate?: string;
  fundingStrategy?: { bidPercentage?: string };
};

type Policy = { name?: string; [key: string]: any };

type StoreInfo = { key: string; connected: boolean; updatedAt?: string };

type AnalyticsReport = {
  listingId?: string;
  impressions?: number;
  clicks?: number;
  views?: number;
  transactions?: number;
  ctr?: number;
  sellThroughRate?: number;
};

type MonitorRow = {
  sku: string;
  supplier_url: string;
  ebay_listing_id?: string | null;
  last_checked?: number;
  last_cost?: number;
  last_status?: string;
  alert_type?: string | null;
  alert_message?: string | null;
  margin_rate?: number;
  list_price?: number;
};

// ─── Helpers ─────────────────────────────────────────────────────────────────

const fmt = (v: any) => (v == null || v === "" ? "—" : String(v));
const fmtCurrency = (v?: string | number) => {
  const n = parseFloat(String(v || "0"));
  return isNaN(n) ? "—" : `$${n.toFixed(2)}`;
};
const fmtDate = (s?: string) => {
  if (!s) return "—";
  try { return new Date(s).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }); }
  catch { return s; }
};

function statusBadge(s?: string) {
  const l = (s || "").toLowerCase();
  if (l === "active" || l === "published" || l === "fulfilled") return "bg-emerald-50 text-emerald-700 ring-emerald-200";
  if (l === "inactive" || l === "ended") return "bg-slate-100 text-slate-600 ring-slate-200";
  if (l === "not_started" || l === "pending") return "bg-amber-50 text-amber-700 ring-amber-200";
  return "bg-slate-100 text-slate-600 ring-slate-200";
}

// ─── Inline editable cell ────────────────────────────────────────────────────

function InlineEdit({
  value, onSave, prefix = "", suffix = "", type = "text",
}: {
  value: string;
  onSave: (v: string) => Promise<void>;
  prefix?: string;
  suffix?: string;
  type?: string;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    if (draft === value) { setEditing(false); return; }
    setSaving(true);
    try { await onSave(draft); setEditing(false); }
    catch { setDraft(value); setEditing(false); }
    finally { setSaving(false); }
  };

  if (editing) {
    return (
      <div className="flex items-center gap-1">
        <input
          autoFocus
          type={type}
          className="w-24 text-sm border border-slate-300 rounded-lg px-2 py-0.5 focus:outline-none focus:ring-2 focus:ring-slate-900/20"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") save(); if (e.key === "Escape") setEditing(false); }}
        />
        <button onClick={save} disabled={saving} className="text-emerald-600 hover:text-emerald-800">
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
        </button>
        <button onClick={() => setEditing(false)} className="text-slate-400 hover:text-slate-600">
          <X className="h-3.5 w-3.5" />
        </button>
      </div>
    );
  }

  return (
    <button
      className="group flex items-center gap-1 text-sm text-slate-900 hover:text-slate-600"
      onClick={() => { setDraft(value); setEditing(true); }}
    >
      {prefix}{value}{suffix}
      <Edit2 className="h-3 w-3 opacity-0 group-hover:opacity-100 text-slate-400 transition-opacity" />
    </button>
  );
}

// ─── Error block (per-tab retry UI) ──────────────────────────────────────────

function TabError({ tabName, message, onRetry }: {
  tabName: string;
  message: string;
  onRetry: () => void;
}) {
  return (
    <div className="py-8 text-center">
      <p className="text-sm text-slate-500 mb-3">
        Could not load {tabName}. {message}
      </p>
      <button
        onClick={onRetry}
        className="text-xs px-3 py-1.5 rounded-lg border border-slate-200 hover:bg-slate-50"
      >
        Retry
      </button>
    </div>
  );
}

// ─── Section wrapper ─────────────────────────────────────────────────────────

function Section({ title, badge, children, loading, action }: {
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

// ─── Store Switcher ───────────────────────────────────────────────────────────

function StoreSwitcher({ stores, current, onChange }: {
  stores: StoreInfo[];
  current: string;
  onChange: (key: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, []);

  return (
    <div className="relative" ref={ref}>
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-2 px-3 py-2 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-sm"
      >
        <Store className="h-3.5 w-3.5 text-slate-500" />
        <span className="font-medium text-slate-800">{current}</span>
        <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
      </button>
      {open && (
        <div className="absolute right-0 mt-1 w-52 bg-white border border-slate-200 rounded-xl shadow-lg z-50 overflow-hidden">
          <div className="px-3 py-2 text-[11px] text-slate-400 font-medium uppercase tracking-wider border-b border-slate-100">
            Switch Store
          </div>
          {stores.map((s) => (
            <button
              key={s.key}
              onClick={() => { onChange(s.key); setOpen(false); }}
              className={`w-full flex items-center gap-2.5 px-3 py-2.5 text-sm hover:bg-slate-50 transition-colors ${
                s.key === current ? "bg-slate-50 font-medium" : ""
              }`}
            >
              <div className={`h-2 w-2 rounded-full flex-shrink-0 ${s.connected ? "bg-emerald-500" : "bg-slate-300"}`} />
              <span className="flex-1 text-left text-slate-800">{s.key}</span>
              {s.key === current && <CheckCircle2 className="h-3.5 w-3.5 text-slate-400" />}
            </button>
          ))}
          <div className="border-t border-slate-100 px-3 py-2">
            <a href="/api/ebay/connect" className="text-xs text-blue-600 hover:text-blue-800">
              + Connect new store
            </a>
          </div>
        </div>
      )}
    </div>
  );
}

// ─── Edit Campaign Modal ──────────────────────────────────────────────────────

function EditCampaignModal({
  campaign,
  onClose,
  onSave,
}: {
  campaign: Campaign;
  onClose: () => void;
  onSave: (id: string, updates: { name?: string; bid?: number; status?: string }) => Promise<void>;
}) {
  const [name, setName] = useState(campaign.campaignName || "");
  const [bid, setBid] = useState(campaign.fundingStrategy?.bidPercentage || "8");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isPaused = (campaign.campaignStatus || "").toUpperCase() === "PAUSED";

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const updates: { name?: string; bid?: number } = {};
      if (name.trim() && name.trim() !== campaign.campaignName) updates.name = name.trim();
      const bidNum = parseFloat(bid);
      if (!isNaN(bidNum) && String(bidNum) !== campaign.fundingStrategy?.bidPercentage) updates.bid = bidNum;
      await onSave(campaign.campaignId!, updates);
      onClose();
    } catch (e: any) {
      setError(e?.message || "Save failed");
    } finally {
      setSaving(false);
    }
  };

  const toggleStatus = async () => {
    setSaving(true);
    setError(null);
    try {
      await onSave(campaign.campaignId!, { status: isPaused ? "RUNNING" : "PAUSED" });
      onClose();
    } catch (e: any) {
      setError(e?.message || "Status change failed");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" onClick={onClose}>
      <div className="absolute inset-0 bg-black/40" />
      <div
        className="relative bg-white rounded-2xl shadow-2xl w-full max-w-sm mx-4 p-5 z-10 space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="text-sm font-semibold text-slate-900">Edit Campaign</div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">
            <X className="h-4 w-4" />
          </button>
        </div>

        {error && (
          <div className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</div>
        )}

        <div className="space-y-3">
          <div>
            <label className="text-xs font-medium text-slate-700 block mb-1">Campaign Name</label>
            <input
              type="text"
              className="w-full text-sm border border-slate-300 rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-slate-900/20"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={80}
            />
          </div>
          <div>
            <label className="text-xs font-medium text-slate-700 block mb-1">Bid Rate (%)</label>
            <input
              type="number"
              min={1}
              max={20}
              step={0.5}
              className="w-full text-sm border border-slate-300 rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-slate-900/20"
              value={bid}
              onChange={(e) => setBid(e.target.value)}
            />
          </div>
        </div>

        <div className="flex items-center gap-2 pt-1">
          <button
            onClick={toggleStatus}
            disabled={saving}
            className={`flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium border transition-colors disabled:opacity-50 ${
              isPaused
                ? "border-emerald-200 text-emerald-700 bg-emerald-50 hover:bg-emerald-100"
                : "border-amber-200 text-amber-700 bg-amber-50 hover:bg-amber-100"
            }`}
          >
            {isPaused ? <PlayCircle className="h-3.5 w-3.5" /> : <PauseCircle className="h-3.5 w-3.5" />}
            {isPaused ? "Resume" : "Pause"}
          </button>
          <div className="flex-1" />
          <button
            onClick={onClose}
            className="px-3 py-2 rounded-lg text-sm text-slate-600 border border-slate-200 hover:bg-slate-50"
          >
            Cancel
          </button>
          <button
            onClick={save}
            disabled={saving}
            className="px-4 py-2 rounded-lg text-sm font-medium bg-slate-900 text-white hover:bg-slate-700 disabled:opacity-50 flex items-center gap-1.5"
          >
            {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            Save
          </button>
        </div>
      </div>
    </div>
  );
}


// ─── Create Campaign Modal ────────────────────────────────────────────────────

function CreateCampaignModal({
  listings,
  onClose,
  onCreate,
}: {
  listings: Offer[];
  onClose: () => void;
  onCreate: (name: string, bid: number, listingIds: string[]) => Promise<void>;
}) {
  const [name, setName] = useState("");
  const [bid, setBid] = useState("8");
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const activeListings = listings.filter((l) => (l.status || "").toUpperCase() === "ACTIVE");

  const toggleId = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  };

  const create = async () => {
    if (!name.trim()) { setError("Campaign name is required"); return; }
    const bidNum = parseFloat(bid);
    if (isNaN(bidNum) || bidNum < 1 || bidNum > 20) { setError("Bid rate must be 1–20%"); return; }
    setSaving(true);
    setError(null);
    try {
      await onCreate(name.trim(), bidNum, Array.from(selectedIds));
      onClose();
    } catch (e: any) {
      setError(e?.message || "Create failed");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" onClick={onClose}>
      <div className="absolute inset-0 bg-black/40" />
      <div
        className="relative bg-white rounded-2xl shadow-2xl w-full max-w-md mx-4 p-5 z-10 space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="text-sm font-semibold text-slate-900">Create Campaign</div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">
            <X className="h-4 w-4" />
          </button>
        </div>

        {error && (
          <div className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</div>
        )}

        <div className="space-y-3">
          <div>
            <label className="text-xs font-medium text-slate-700 block mb-1">Campaign Name</label>
            <input
              type="text"
              placeholder="e.g. Spring Sale 2025"
              className="w-full text-sm border border-slate-300 rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-slate-900/20"
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={80}
            />
          </div>
          <div>
            <label className="text-xs font-medium text-slate-700 block mb-1">Bid Rate (%)</label>
            <input
              type="number"
              min={1}
              max={20}
              step={0.5}
              className="w-28 text-sm border border-slate-300 rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-slate-900/20"
              value={bid}
              onChange={(e) => setBid(e.target.value)}
            />
          </div>

          {activeListings.length > 0 && (
            <div>
              <label className="text-xs font-medium text-slate-700 block mb-1">
                Include Listings <span className="text-slate-400 font-normal">(optional)</span>
              </label>
              <div className="border border-slate-200 rounded-xl divide-y divide-slate-100 max-h-48 overflow-y-auto">
                {activeListings.map((l) => (
                  <label key={l.offerId} className="flex items-center gap-2.5 px-3 py-2 cursor-pointer hover:bg-slate-50">
                    <input
                      type="checkbox"
                      className="rounded"
                      checked={selectedIds.has(l.listingId || "")}
                      onChange={() => l.listingId && toggleId(l.listingId)}
                    />
                    <span className="text-xs text-slate-700 flex-1 truncate">{l.title || l.sku || l.listingId}</span>
                    {l.price?.value && <span className="text-xs text-slate-500">${l.price.value}</span>}
                  </label>
                ))}
              </div>
              {selectedIds.size > 0 && (
                <div className="text-[10px] text-slate-400 mt-1">{selectedIds.size} listing{selectedIds.size !== 1 ? "s" : ""} selected</div>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 pt-1">
          <button onClick={onClose} className="px-3 py-2 rounded-lg text-sm text-slate-600 border border-slate-200 hover:bg-slate-50">
            Cancel
          </button>
          <button
            onClick={create}
            disabled={saving}
            className="px-4 py-2 rounded-lg text-sm font-medium bg-slate-900 text-white hover:bg-slate-700 disabled:opacity-50 flex items-center gap-1.5"
          >
            {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            Create Campaign
          </button>
        </div>
      </div>
    </div>
  );
}


// ─── Hub Page ─────────────────────────────────────────────────────────────────

export default function Hub() {
  const [currentStore, setCurrentStore] = useState("moissanite");
  const [stores, setStores] = useState<StoreInfo[]>([]);
  const [listings, setListings] = useState<Offer[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [policies, setPolicies] = useState<{ fulfillmentPolicies?: Policy[]; paymentPolicies?: Policy[]; returnPolicies?: Policy[]; notEligible?: boolean; message?: string; optInUrl?: string } | null>(null);
  const [analytics, setAnalytics] = useState<AnalyticsReport[]>([]);
  const [monitors, setMonitors] = useState<MonitorRow[]>([]);
  const [ebayStatus, setEbayStatus] = useState<any>(null);

  const [loadingListings, setLoadingListings] = useState(false);
  const [loadingOrders, setLoadingOrders] = useState(false);
  const [loadingCampaigns, setLoadingCampaigns] = useState(false);
  const [loadingPolicies, setLoadingPolicies] = useState(false);
  const [loadingAnalytics, setLoadingAnalytics] = useState(false);

  const [error, setError] = useState<string | null>(null);
  const [listingsError, setListingsError] = useState<string | null>(null);
  const [ordersError, setOrdersError] = useState<string | null>(null);
  const [campaignsError, setCampaignsError] = useState<string | null>(null);
  const [analyticsError, setAnalyticsError] = useState<string | null>(null);
  const [analyticsEbayErrors, setAnalyticsEbayErrors] = useState<any[]>([]);
  const [lastAnalyticsCheck, setLastAnalyticsCheck] = useState<number | null>(null);
  const [analyticsStartDate, setAnalyticsStartDate] = useState(() => {
    const d = new Date(); d.setDate(d.getDate() - 90); return d.toISOString().split("T")[0];
  });
  const [analyticsEndDate, setAnalyticsEndDate] = useState(() => {
    const d = new Date(); d.setDate(d.getDate() - 1); return d.toISOString().split("T")[0];
  });
  const [activeTab, setActiveTab] = useState<"listings" | "orders" | "campaigns" | "analytics" | "policies">("listings");

  const [expandedOrder, setExpandedOrder] = useState<string | null>(null);

  // Campaign management
  const [editCampaign, setEditCampaign] = useState<Campaign | null>(null);
  const [showCreateCampaign, setShowCreateCampaign] = useState(false);
  const [expandedCampaignId, setExpandedCampaignId] = useState<string | null>(null);
  const [campaignAds, setCampaignAds] = useState<Record<string, any[]>>({});
  const [campaignAnalytics, setCampaignAnalytics] = useState<Record<string, AnalyticsReport[]>>({});

  const storeParam = `?store=${encodeURIComponent(currentStore)}`;

  const fetchStores = useCallback(async () => {
    try {
      const r = await fetch("/api/stores");
      const d = await r.json();
      setStores(d.stores || []);
      if (d.current) setCurrentStore(d.current);
    } catch { }
  }, []);

  const fetchMonitors = useCallback(async () => {
    try {
      const r = await fetch("/api/monitor");
      const d = await r.json();
      setMonitors(d.monitors || []);
    } catch { }
  }, []);

  const fetchListings = useCallback(async () => {
    setLoadingListings(true);
    try {
      const r = await fetch(`/api/ebay/listings${storeParam}`);
      const d = await r.json();
      if (!r.ok) throw new Error(d?.message || "Failed to load listings");
      setListings(d.offers || []);
      setListingsError(null);
    } catch (e: any) {
      setListingsError(e?.message || "Failed to load");
      setError(e?.message || "Could not load listings");
    } finally {
      setLoadingListings(false);
    }
  }, [storeParam]);

  const fetchOrders = useCallback(async () => {
    setLoadingOrders(true);
    try {
      const r = await fetch(`/api/ebay/orders?limit=50&store=${encodeURIComponent(currentStore)}`);
      const d = await r.json();
      if (!r.ok) throw new Error(d?.message || "Failed to load orders");
      setOrders(d.orders || []);
      setOrdersError(null);
    } catch (e: any) {
      setOrdersError(e?.message || "Failed to load");
      setError(e?.message || "Could not load orders");
    } finally {
      setLoadingOrders(false);
    }
  }, [currentStore]);

  const fetchCampaigns = useCallback(async () => {
    setLoadingCampaigns(true);
    try {
      const r = await fetch(`/api/ebay/campaigns${storeParam}`);
      const d = await r.json();
      if (!r.ok) throw new Error(d?.message || "Failed to load campaigns");
      setCampaigns(d.campaigns || []);
      setCampaignsError(null);
    } catch (e: any) {
      setCampaignsError(e?.message || "Failed to load");
      setError(e?.message || "Could not load campaigns");
    } finally {
      setLoadingCampaigns(false);
    }
  }, [storeParam]);

  const fetchPolicies = useCallback(async () => {
    setLoadingPolicies(true);
    try {
      const r = await fetch(`/api/ebay/policies${storeParam}`);
      const d = await r.json();
      if (!r.ok) throw new Error(d?.message || "Failed to load policies");
      setPolicies(d);
    } catch (e: any) {
      setError(e?.message || "Could not load policies");
    } finally {
      setLoadingPolicies(false);
    }
  }, [storeParam]);

  const fetchAnalytics = useCallback(async (listingIdsToFetch: string[], startDate?: string, endDate?: string) => {
    if (!listingIdsToFetch.length) {
      setAnalytics([]);
      setAnalyticsEbayErrors([]);
      return;
    }
    setLoadingAnalytics(true);
    try {
      const r = await fetch("/api/ebay/analytics", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          listingIds: listingIdsToFetch,
          store: currentStore,
          start_date: startDate || analyticsStartDate,
          end_date: endDate || analyticsEndDate,
        }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d?.message || "Analytics failed");
      setAnalytics(d.reports || []);
      setAnalyticsEbayErrors(d.errors || []);
      setAnalyticsError(null);
      setLastAnalyticsCheck(Date.now());
    } catch (e: any) {
      setAnalyticsError(e?.message || "Failed to load");
      setError(e?.message || "Could not load analytics");
    } finally {
      setLoadingAnalytics(false);
    }
  }, [currentStore, analyticsStartDate, analyticsEndDate]);

  const refreshEbayStatus = useCallback(async () => {
    try {
      const r = await fetch(`/api/ebay/status${storeParam}`);
      setEbayStatus(await r.json());
    } catch { setEbayStatus(null); }
  }, [storeParam]);

  useEffect(() => {
    fetchStores();
    refreshEbayStatus();
    fetchListings();
    fetchOrders();
    fetchMonitors();
  }, [currentStore]); // eslint-disable-line

  useEffect(() => {
    if (activeTab === "campaigns" && campaigns.length === 0) fetchCampaigns();
    if (activeTab === "policies" && !policies) fetchPolicies();
  }, [activeTab]); // eslint-disable-line

  // Fetch analytics when the tab is active AND listings are available
  useEffect(() => {
    if (activeTab === "analytics" && listings.length > 0) {
      const ids = listings.map((l) => l.listingId).filter(Boolean) as string[];
      if (ids.length > 0) fetchAnalytics(ids);
    }
  }, [activeTab, listings.length]); // eslint-disable-line

  async function switchStore(key: string) {
    setCurrentStore(key);
    await fetch("/api/stores/current", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ store: key }),
    });
    setListings([]);
    setOrders([]);
    setCampaigns([]);
    setPolicies(null);
    setAnalytics([]);
  }

  async function updateListingPrice(offerId: string, newPrice: string) {
    const price = parseFloat(newPrice.replace(/[^0-9.]/g, ""));
    if (isNaN(price) || price <= 0) throw new Error("Invalid price");
    const r = await fetch(`/api/ebay/listings/${offerId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ price, store: currentStore }),
    });
    if (!r.ok) throw new Error("Price update failed");
    setListings((prev) =>
      prev.map((l) => l.offerId === offerId ? { ...l, price: { value: price.toFixed(2), currency: "USD" } } : l)
    );
  }

  async function updateListingQty(offerId: string, sku: string, newQty: string) {
    const qty = parseInt(newQty, 10);
    if (isNaN(qty) || qty < 0) throw new Error("Invalid quantity");
    const r = await fetch(`/api/ebay/listings/${offerId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ quantity: qty, sku, store: currentStore }),
    });
    if (!r.ok) throw new Error("Quantity update failed");
    setListings((prev) =>
      prev.map((l) => l.offerId === offerId ? { ...l, availableQuantity: qty } : l)
    );
  }

  async function endListing(offerId: string) {
    if (!window.confirm("End this listing on eBay?")) return;
    const r = await fetch(`/api/ebay/listings/${offerId}/end`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ store: currentStore }),
    });
    if (r.ok) {
      setListings((prev) => prev.map((l) => l.offerId === offerId ? { ...l, status: "ENDED" } : l));
    } else {
      setError("Failed to end listing");
    }
  }

  async function handleUpdateCampaign(
    campaignId: string,
    updates: { name?: string; bid?: number; status?: string },
  ) {
    const payload: any = { store: currentStore };
    if (updates.name !== undefined) payload.name = updates.name;
    if (updates.bid !== undefined) payload.bidPercentage = updates.bid;
    if (updates.status !== undefined) payload.status = updates.status;
    const r = await fetch(`/api/ebay/campaigns/${campaignId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      throw new Error(d?.message || "Update failed");
    }
    // Refresh campaigns list
    await fetchCampaigns();
  }

  async function handleCreateCampaign(name: string, bid: number, listingIds: string[]) {
    const r = await fetch("/api/ebay/campaigns", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, bidPercentage: bid, listingIds, store: currentStore }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d?.message || "Create failed");
    await fetchCampaigns();
  }

  async function expandCampaign(campaignId: string) {
    if (expandedCampaignId === campaignId) {
      setExpandedCampaignId(null);
      return;
    }
    setExpandedCampaignId(campaignId);
    // Fetch ads if not cached
    if (!campaignAds[campaignId]) {
      try {
        const r = await fetch(`/api/ebay/campaigns/${campaignId}/ads${storeParam}`);
        const d = await r.json();
        const ads = d.ads || [];
        setCampaignAds((prev) => ({ ...prev, [campaignId]: ads }));
        // Fetch analytics for these listing IDs
        const listingIds = ads.map((a: any) => a.listingId).filter(Boolean);
        if (listingIds.length > 0) {
          const ar = await fetch("/api/ebay/analytics", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ listingIds, store: currentStore }),
          });
          const ad = await ar.json();
          setCampaignAnalytics((prev) => ({ ...prev, [campaignId]: ad.reports || [] }));
        }
      } catch { }
    }
  }

  // Stats
  const activeListings = listings.filter((l) => (l.status || "").toLowerCase() === "active").length;
  const pendingOrders = orders.filter((o) => (o.orderFulfillmentStatus || "").toLowerCase() !== "fulfilled").length;
  const totalRevenue = orders.reduce((sum, o) => {
    const v = parseFloat(o.pricingSummary?.total?.value || "0");
    return sum + (isNaN(v) ? 0 : v);
  }, 0);

  const tabs = [
    { id: "listings", label: "Active Listings", count: listings.length, icon: Package },
    { id: "orders", label: "Orders", count: orders.length, icon: ShoppingCart },
    { id: "campaigns", label: "Promoted", count: campaigns.length, icon: TrendingUp },
    { id: "analytics", label: "Analytics", count: null, icon: BarChart2 },
    { id: "policies", label: "Policies", count: null, icon: null },
  ] as const;

  return (
    <Layout>
      <div className="p-6 space-y-5 max-w-screen-xl">
        {/* Header */}
        <div className="flex items-center justify-between">
          <div>
            <div className="text-xs text-slate-500 font-medium uppercase tracking-wider">Hub</div>
            <h1 className="text-xl font-semibold text-slate-900 mt-0.5">Seller Command Center</h1>
          </div>
          <div className="flex items-center gap-2">
            <div className={`flex items-center gap-1.5 text-xs font-medium px-2.5 py-1.5 rounded-full ${ebayStatus?.connected ? "bg-emerald-50 text-emerald-700" : "bg-amber-50 text-amber-700"}`}>
              <div className={`h-1.5 w-1.5 rounded-full ${ebayStatus?.connected ? "bg-emerald-500" : "bg-amber-500"}`} />
              {ebayStatus?.connected ? "Connected" : "Not Connected"}
            </div>
            <StoreSwitcher stores={stores} current={currentStore} onChange={switchStore} />
            <button
              onClick={() => { fetchListings(); fetchOrders(); refreshEbayStatus(); }}
              className="p-2 rounded-xl border border-slate-200 bg-white hover:bg-slate-50"
            >
              <RefreshCw className="h-4 w-4 text-slate-600" />
            </button>
          </div>
        </div>

        {/* Error */}
        {error && (
          <div className="flex items-center gap-3 bg-red-50 border border-red-200 text-red-700 text-sm px-4 py-3 rounded-xl">
            <AlertTriangle className="h-4 w-4 flex-shrink-0" />
            <span className="flex-1">{error}</span>
            <button onClick={() => setError(null)}><X className="h-4 w-4" /></button>
          </div>
        )}

        {/* Stats */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          {[
            { label: "Active Listings", value: activeListings, icon: Package, color: "text-blue-600 bg-blue-50" },
            { label: "Pending Orders", value: pendingOrders, icon: ShoppingCart, color: "text-amber-600 bg-amber-50" },
            { label: "Total Orders", value: orders.length, icon: TrendingUp, color: "text-emerald-600 bg-emerald-50" },
            { label: "Revenue", value: `$${totalRevenue.toFixed(0)}`, icon: DollarSign, color: "text-purple-600 bg-purple-50" },
          ].map(({ label, value, icon: Icon, color }) => (
            <div key={label} className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm">
              <div className={`inline-flex p-2 rounded-xl ${color} mb-3`}>
                <Icon className="h-4 w-4" />
              </div>
              <div className="text-2xl font-bold text-slate-900">{value}</div>
              <div className="text-xs text-slate-500 mt-0.5">{label}</div>
            </div>
          ))}
        </div>

        {/* Tabs */}
        <div className="flex gap-1 border-b border-slate-200">
          {tabs.map((t) => (
            <button
              key={t.id}
              onClick={() => setActiveTab(t.id)}
              className={`px-4 py-2.5 text-sm font-medium transition-colors relative ${
                activeTab === t.id
                  ? "text-slate-900 after:absolute after:bottom-0 after:left-0 after:right-0 after:h-0.5 after:bg-slate-900"
                  : "text-slate-500 hover:text-slate-700"
              }`}
            >
              {t.label}
              {t.count != null && t.count > 0 && (
                <span className="ml-1.5 px-1.5 py-0.5 rounded-full bg-slate-100 text-slate-600 text-[11px]">{t.count}</span>
              )}
            </button>
          ))}
        </div>

        {/* ── Active Listings ── */}
        {activeTab === "listings" && (
          <Section title="Active Listings" badge={listings.length} loading={loadingListings}>
            {/* Monitor alert banners — only confirmed OOS gets red */}
            {monitors.filter((m) => m.alert_type === "out_of_stock" && m.last_status === "out_of_stock").map((m) => (
              <div key={m.sku} className="flex items-start gap-3 px-4 py-3 bg-red-600 text-white text-sm">
                <AlertTriangle className="h-4 w-4 flex-shrink-0 mt-0.5" />
                <div className="flex-1">
                  <span className="font-semibold">{m.sku} — Out of Stock (confirmed).</span>{" "}
                  <a href={m.supplier_url} target="_blank" rel="noreferrer" className="underline opacity-80 text-xs">{m.supplier_url}</a>
                  {m.last_checked && (
                    <span className="ml-2 text-xs opacity-70">
                      Checked {new Date(m.last_checked * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}
                    </span>
                  )}
                </div>
                <button onClick={async () => { await fetch(`/api/monitor/${m.sku}/dismiss`, { method: "POST" }); fetchMonitors(); }} className="text-white/70 hover:text-white text-xs">Dismiss</button>
              </div>
            ))}
            {monitors.filter((m) => m.alert_type === "price_change").map((m) => (
              <div key={m.sku} className="flex items-start gap-3 px-4 py-3 bg-amber-500 text-white text-sm">
                <AlertTriangle className="h-4 w-4 flex-shrink-0 mt-0.5" />
                <div className="flex-1">
                  <span className="font-semibold">{m.sku} — Price Change.</span>{" "}
                  <span className="text-xs opacity-90">{m.alert_message}</span>
                  {m.last_checked && (
                    <span className="ml-2 text-xs opacity-70">
                      · {new Date(m.last_checked * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}
                    </span>
                  )}
                </div>
                <button onClick={async () => { await fetch(`/api/monitor/${m.sku}/dismiss`, { method: "POST" }); fetchMonitors(); }} className="text-white/70 hover:text-white text-xs">Dismiss</button>
              </div>
            ))}
            {listingsError ? (
              <TabError tabName="listings" message={listingsError} onRetry={fetchListings} />
            ) : listings.length === 0 && !loadingListings ? (
              <div className="py-12 text-center text-slate-500 text-sm">
                No active listings found. Publish products from the Analyze page.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="bg-slate-50 text-xs text-slate-500 font-medium">
                      <th className="px-4 py-3 text-left">Title / SKU</th>
                      <th className="px-4 py-3 text-right w-32">Price</th>
                      <th className="px-4 py-3 text-right w-24">Qty</th>
                      <th className="px-4 py-3 text-center w-28">Status</th>
                      <th className="px-4 py-3 text-center w-32">
                        <div className="flex items-center justify-center gap-1.5">
                          <span>Stock</span>
                          <button
                            type="button"
                            title="Trigger an immediate stock check across all monitored SKUs (takes ~2 min for 22 SKUs)"
                            onClick={async () => {
                              try {
                                await fetch("/api/monitor/run", { method: "POST" });
                                // Background check takes ~3-5s per SKU. Poll every 5s
                                // for 2 minutes so the user sees rows refresh as they land.
                                let ticks = 0;
                                const handle = setInterval(() => {
                                  ticks += 1;
                                  fetchMonitors();
                                  if (ticks >= 24) clearInterval(handle);
                                }, 5000);
                              } catch {}
                            }}
                            className="text-slate-400 hover:text-slate-700 text-[10px] font-normal underline decoration-dotted"
                          >
                            refresh
                          </button>
                        </div>
                      </th>
                      <th className="px-4 py-3 text-right w-28">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {listings.map((listing) => {
                      // Match by hardcoded ebay_listing_id first (source of truth),
                      // fall back to SKU. The listing-ID join is authoritative because
                      // eBay CustomLabels drift and are unreliable.
                      const listingId = String(listing.listingId || "");
                      const listingSku = (listing.sku || "").trim().toLowerCase();
                      const mon =
                        (listingId && monitors.find((m) => String(m.ebay_listing_id || "") === listingId)) ||
                        (listingSku && monitors.find((m) => (m.sku || "").trim().toLowerCase() === listingSku)) ||
                        undefined;
                      // Stock status display — honest labels per CLAUDE.md
                      // "Unmonitored" = no SKU or no monitor row (not waiting, just unlinked)
                      // "Check Failed" = monitor exists but last check didn't succeed
                      // "In Stock" / "Out of Stock" = confirmed by supplier page
                      const stockStatus = mon
                        ? mon.last_status === "out_of_stock" ? "Out of Stock"
                          : mon.last_status === "low_stock" ? "Low Stock"
                          : mon.last_status === "check_failed" ? "Check Failed"
                          : mon.last_status === "in_stock" || mon.last_status === "active" ? "In Stock"
                          : "Check Failed"
                        : listingSku ? "Check Failed" : "Unmonitored";
                      const stockDot = stockStatus === "Out of Stock" ? "bg-red-500"
                        : stockStatus === "Low Stock" ? "bg-amber-400"
                        : stockStatus === "In Stock" ? "bg-emerald-500"
                        : "bg-slate-300";
                      const stockTextColor = stockStatus === "Out of Stock" ? "text-red-600 font-medium"
                        : stockStatus === "Low Stock" ? "text-amber-600 font-medium"
                        : stockStatus === "In Stock" ? "text-emerald-600"
                        : "text-slate-400";
                      const lastChecked = mon?.last_checked
                        ? new Date(mon.last_checked * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
                        : null;
                      return (
                      <tr key={listing.offerId} className="border-t border-slate-100 hover:bg-slate-50/50">
                        <td className="px-4 py-3">
                          <div className="font-medium text-slate-900 text-sm leading-snug max-w-xs truncate">
                            {listing.title || listing.sku || fmt(listing.offerId)}
                          </div>
                          <div className="text-xs text-slate-500 mt-0.5">SKU: {listing.sku || "—"}</div>
                          {listing.listingId && (
                            <a
                              href={`https://www.ebay.com/itm/${listing.listingId}`}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-xs text-blue-600 hover:text-blue-800 mt-0.5"
                            >
                              <ExternalLink className="h-3 w-3" />View on eBay
                            </a>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <InlineEdit
                            value={listing.price?.value || "0"}
                            prefix="$"
                            type="number"
                            onSave={(v) => updateListingPrice(listing.offerId!, v)}
                          />
                        </td>
                        <td className="px-4 py-3 text-right">
                          <InlineEdit
                            value={String(listing.availableQuantity ?? 0)}
                            type="number"
                            onSave={(v) => updateListingQty(listing.offerId!, listing.sku!, v)}
                          />
                        </td>
                        <td className="px-4 py-3 text-center">
                          <span className={`inline-flex px-2 py-1 rounded-full text-xs font-medium ring-1 ${statusBadge(listing.status)}`}>
                            {listing.status || "—"}
                          </span>
                        </td>
                        <td className="px-4 py-3 text-center">
                          {mon?.supplier_url ? (
                            <a href={mon.supplier_url} target="_blank" rel="noreferrer"
                               className="inline-flex items-center justify-center gap-1.5 hover:opacity-75 transition-opacity">
                              <div className={`h-2 w-2 rounded-full flex-shrink-0 ${stockDot}`} />
                              <span className={`text-xs ${stockTextColor}`}>{stockStatus}</span>
                            </a>
                          ) : (
                            <div className="flex items-center justify-center gap-1.5">
                              <div className={`h-2 w-2 rounded-full flex-shrink-0 ${stockDot}`} />
                              <span className={`text-xs ${stockTextColor}`}>{stockStatus}</span>
                            </div>
                          )}
                          {lastChecked && <div className="text-[10px] text-slate-400 mt-0.5">{lastChecked}</div>}
                          {mon?.alert_type === "price_change" && (
                            <div className="text-[10px] text-amber-600 mt-0.5 font-medium">Price changed</div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <button
                            onClick={() => endListing(listing.offerId!)}
                            className="text-xs px-2.5 py-1.5 rounded-lg border border-red-200 text-red-600 bg-white hover:bg-red-50"
                          >
                            End
                          </button>
                        </td>
                      </tr>
                    );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Section>
        )}

        {/* ── Orders ── */}
        {activeTab === "orders" && (
          <Section title="Orders" badge={orders.length} loading={loadingOrders}>
            {ordersError ? (
              <TabError tabName="orders" message={ordersError} onRetry={fetchOrders} />
            ) : orders.length === 0 && !loadingOrders ? (
              <div className="py-12 text-center text-slate-500 text-sm">No orders found.</div>
            ) : (
              <div className="divide-y divide-slate-100">
                {orders.map((order) => {
                  const buyer = order.fulfillmentStartInstructions?.[0]?.shippingStep?.shipTo?.fullName || "—";
                  const total = fmtCurrency(order.pricingSummary?.total?.value);
                  const isExpanded = expandedOrder === order.orderId;
                  return (
                    <div key={order.orderId}>
                      <div
                        className="px-5 py-4 flex items-center gap-4 hover:bg-slate-50/50 cursor-pointer"
                        onClick={() => setExpandedOrder(isExpanded ? null : (order.orderId || null))}
                      >
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="font-medium text-sm text-slate-900">{order.orderId?.slice(-8) || "—"}</span>
                            <span className={`inline-flex px-2 py-0.5 rounded-full text-xs font-medium ring-1 ${statusBadge(order.orderFulfillmentStatus)}`}>
                              {order.orderFulfillmentStatus || "—"}
                            </span>
                          </div>
                          <div className="text-xs text-slate-500 mt-0.5">
                            {fmtDate(order.creationDate)} · {buyer} · {order.lineItems?.length || 0} item(s)
                          </div>
                        </div>
                        <div className="text-sm font-semibold text-slate-900 tabular-nums">{total}</div>
                        {isExpanded ? <ChevronUp className="h-4 w-4 text-slate-400" /> : <ChevronDown className="h-4 w-4 text-slate-400" />}
                      </div>
                      {isExpanded && (
                        <div className="px-5 pb-4 space-y-2">
                          {(order.lineItems || []).map((item) => (
                            <div key={item.lineItemId} className="flex items-center gap-3 bg-slate-50 rounded-xl px-3 py-2">
                              <Package className="h-4 w-4 text-slate-400 flex-shrink-0" />
                              <div className="flex-1 text-xs text-slate-700">{item.title || "Unknown item"}</div>
                              <div className="text-xs text-slate-500">Qty: {item.quantity || 1}</div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </Section>
        )}

        {/* ── Promoted Listings ── */}
        {activeTab === "campaigns" && (
          <Section
            title="Promoted Listing Campaigns"
            badge={campaigns.length}
            loading={loadingCampaigns}
            action={
              <button
                onClick={() => setShowCreateCampaign(true)}
                className="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg bg-slate-900 text-white hover:bg-slate-700"
              >
                <Plus className="h-3.5 w-3.5" /> Create Campaign
              </button>
            }
          >
            {campaignsError ? (
              <TabError tabName="campaigns" message={campaignsError} onRetry={fetchCampaigns} />
            ) : campaigns.length === 0 && !loadingCampaigns ? (
              <div className="py-12 text-center text-slate-500 text-sm">
                No promoted listing campaigns.{" "}
                <button
                  onClick={() => setShowCreateCampaign(true)}
                  className="text-blue-600 hover:text-blue-800 underline"
                >
                  Create one
                </button>{" "}
                or publish a listing with a promoted rate.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="bg-slate-50 text-xs text-slate-500 font-medium">
                      <th className="px-4 py-3 text-left">Campaign</th>
                      <th className="px-4 py-3 text-right w-28">Bid Rate</th>
                      <th className="px-4 py-3 text-center w-28">Status</th>
                      <th className="px-4 py-3 text-right w-28">Start Date</th>
                      <th className="px-4 py-3 text-right w-24">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {campaigns.map((c) => {
                      const isExpanded = expandedCampaignId === c.campaignId;
                      const ads = campaignAds[c.campaignId || ""] || [];
                      const analyticsForCampaign = campaignAnalytics[c.campaignId || ""] || [];
                      return (
                        <React.Fragment key={c.campaignId}>
                          <tr
                            className="border-t border-slate-100 hover:bg-slate-50/50 cursor-pointer"
                            onClick={() => c.campaignId && expandCampaign(c.campaignId)}
                          >
                            <td className="px-4 py-3">
                              <div className="font-medium text-slate-900 flex items-center gap-1.5">
                                {c.campaignName || c.campaignId}
                                {isExpanded ? <ChevronUp className="h-3.5 w-3.5 text-slate-400" /> : <ChevronDown className="h-3.5 w-3.5 text-slate-400" />}
                              </div>
                              <div className="text-xs text-slate-400">{c.campaignId}</div>
                            </td>
                            <td className="px-4 py-3 text-right">
                              <span className="font-semibold text-slate-900">{c.fundingStrategy?.bidPercentage || "—"}%</span>
                            </td>
                            <td className="px-4 py-3 text-center">
                              <span className={`inline-flex px-2 py-1 rounded-full text-xs font-medium ring-1 ${statusBadge(c.campaignStatus)}`}>
                                {c.campaignStatus || "—"}
                              </span>
                            </td>
                            <td className="px-4 py-3 text-right text-slate-600 text-xs">{fmtDate(c.startDate)}</td>
                            <td className="px-4 py-3 text-right" onClick={(e) => e.stopPropagation()}>
                              <button
                                onClick={() => setEditCampaign(c)}
                                className="inline-flex items-center gap-1 text-xs px-2.5 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                              >
                                <Edit2 className="h-3 w-3" /> Edit
                              </button>
                            </td>
                          </tr>
                          {isExpanded && (
                            <tr className="border-t border-slate-100 bg-slate-50/50">
                              <td colSpan={5} className="px-5 py-3">
                                {ads.length === 0 ? (
                                  <div className="text-xs text-slate-400 py-2">No ads found for this campaign.</div>
                                ) : (
                                  <div className="space-y-2">
                                    <div className="text-xs font-medium text-slate-600 mb-2">{ads.length} ad{ads.length !== 1 ? "s" : ""} in this campaign</div>
                                    <div className="overflow-x-auto">
                                      <table className="w-full text-xs">
                                        <thead>
                                          <tr className="text-slate-400 font-medium">
                                            <th className="text-left pb-1.5">Listing</th>
                                            <th className="text-right pb-1.5 w-28">Impressions</th>
                                            <th className="text-right pb-1.5 w-20">Clicks</th>
                                            <th className="text-right pb-1.5 w-20">Sold</th>
                                            <th className="text-right pb-1.5 w-16">CTR</th>
                                          </tr>
                                        </thead>
                                        <tbody>
                                          {ads.map((ad: any, i: number) => {
                                            const perf = analyticsForCampaign.find((r) => r.listingId === ad.listingId);
                                            return (
                                              <tr key={ad.adId || i} className="border-t border-slate-100">
                                                <td className="py-1.5 pr-4">
                                                  {ad.listingId ? (
                                                    <a
                                                      href={`https://www.ebay.com/itm/${ad.listingId}`}
                                                      target="_blank"
                                                      rel="noreferrer"
                                                      className="text-blue-600 hover:text-blue-800 inline-flex items-center gap-1"
                                                    >
                                                      <ExternalLink className="h-3 w-3" />{ad.listingId}
                                                    </a>
                                                  ) : "—"}
                                                  <div className="text-slate-400 text-[10px]">Bid: {ad.bidPercentage || "—"}%</div>
                                                </td>
                                                <td className="py-1.5 text-right tabular-nums text-slate-700">
                                                  {perf?.impressions != null ? perf.impressions.toLocaleString() : "—"}
                                                </td>
                                                <td className="py-1.5 text-right tabular-nums text-slate-700">
                                                  {perf?.clicks != null ? perf.clicks.toLocaleString() : "—"}
                                                </td>
                                                <td className="py-1.5 text-right tabular-nums text-slate-700">
                                                  {perf?.transactions != null ? perf.transactions : "—"}
                                                </td>
                                                <td className="py-1.5 text-right tabular-nums text-slate-500">
                                                  {perf?.ctr != null ? `${(perf.ctr * 100).toFixed(2)}%` : "—"}
                                                </td>
                                              </tr>
                                            );
                                          })}
                                        </tbody>
                                      </table>
                                    </div>
                                  </div>
                                )}
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Section>
        )}

        {/* Campaign modals */}
        {editCampaign && (
          <EditCampaignModal
            campaign={editCampaign}
            onClose={() => setEditCampaign(null)}
            onSave={handleUpdateCampaign}
          />
        )}
        {showCreateCampaign && (
          <CreateCampaignModal
            listings={listings}
            onClose={() => setShowCreateCampaign(false)}
            onCreate={handleCreateCampaign}
          />
        )}

        {/* ── Analytics ── */}
        {activeTab === "analytics" && (() => {
          // Compute date range span for 90-day validation
          const startMs = new Date(analyticsStartDate).getTime();
          const endMs = new Date(analyticsEndDate).getTime();
          const rangeDays = Math.ceil((endMs - startMs) / (1000 * 60 * 60 * 24));
          const rangeExceeds90 = rangeDays > 90;

          // Sort analytics by impressions descending
          const sortedAnalytics = [...analytics].sort(
            (a, b) => (b.impressions || 0) - (a.impressions || 0)
          );

          // Helper: get views from either `views` or `clicks` field (backend maps eBay views to clicks)
          const getViews = (row: AnalyticsReport) => row.views ?? row.clicks;

          return (
          <Section
            title="Listing Performance"
            badge={analytics.length}
            loading={loadingAnalytics}
            action={
              <button
                onClick={() => {
                  const ids = listings.map((l) => l.listingId).filter(Boolean) as string[];
                  fetchAnalytics(ids);
                }}
                className="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
              >
                <RefreshCw className="h-3.5 w-3.5" /> Refresh
              </button>
            }
          >
            <div className="flex items-center gap-3 px-4 py-3 border-b border-slate-100 flex-wrap">
              <label className="text-xs text-slate-500">Start</label>
              <input type="date" value={analyticsStartDate} onChange={(e) => setAnalyticsStartDate(e.target.value)}
                className="text-sm text-slate-900 border border-slate-300 rounded-lg px-2 py-1 focus:outline-none focus:ring-2 focus:ring-slate-900/20" />
              <label className="text-xs text-slate-500">End</label>
              <input type="date" value={analyticsEndDate} onChange={(e) => setAnalyticsEndDate(e.target.value)}
                className="text-sm text-slate-900 border border-slate-300 rounded-lg px-2 py-1 focus:outline-none focus:ring-2 focus:ring-slate-900/20" />
              <button
                onClick={() => {
                  if (rangeExceeds90) return;
                  const ids = listings.map((l) => l.listingId).filter(Boolean) as string[];
                  fetchAnalytics(ids);
                }}
                disabled={rangeExceeds90}
                className="text-xs px-3 py-1.5 rounded-lg bg-slate-900 text-white hover:bg-slate-700 disabled:opacity-50 disabled:cursor-not-allowed"
              >
                Fetch Analytics
              </button>
            </div>
            {rangeExceeds90 && (
              <div className="flex items-center gap-2 px-4 py-2.5 bg-amber-50 border-b border-amber-200 text-amber-700 text-sm">
                <AlertTriangle className="h-4 w-4 flex-shrink-0" />
                eBay Analytics supports a maximum 90-day range. Please select a shorter period.
              </div>
            )}
            {analytics.length === 0 && !loadingAnalytics ? (
              <div className="py-12 text-center">
                <Activity className="h-8 w-8 text-slate-300 mx-auto mb-3" />
                <div className="text-sm text-slate-500 mb-3">
                  No impressions data yet — eBay analytics requires listing
                  activity to accumulate. This is normal for newer stores.
                </div>
                {analyticsEbayErrors.length > 0 && (
                  <div className="text-sm text-red-600 mt-2 mb-2 max-w-md mx-auto">
                    eBay: {analyticsEbayErrors[0]?.message || analyticsEbayErrors[0]?.longMessage || "Unknown error"}
                  </div>
                )}
                {analyticsError && (
                  <div className="text-sm text-red-600 mt-2 mb-2">{analyticsError}</div>
                )}
                {lastAnalyticsCheck && (
                  <div className="text-xs text-slate-400 mt-2">
                    Last checked: {new Date(lastAnalyticsCheck).toLocaleString()}
                  </div>
                )}
                {listings.length > 0 && (
                  <button
                    onClick={() => {
                      const ids = listings.map((l) => l.listingId).filter(Boolean) as string[];
                      fetchAnalytics(ids);
                    }}
                    className="mt-4 text-xs px-4 py-2 rounded-lg bg-slate-900 text-white hover:bg-slate-700"
                  >
                    Fetch Analytics for {listings.length} Listing{listings.length !== 1 ? "s" : ""}
                  </button>
                )}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="bg-slate-50 text-xs text-slate-500 font-medium">
                      <th className="px-4 py-3 text-left">Listing</th>
                      <th className="px-4 py-3 text-right w-32">
                        <div className="flex items-center justify-end gap-1"><Eye className="h-3.5 w-3.5" /> Impressions</div>
                      </th>
                      <th className="px-4 py-3 text-right w-28">
                        <div className="flex items-center justify-end gap-1"><MousePointerClick className="h-3.5 w-3.5" /> Views</div>
                      </th>
                      <th className="px-4 py-3 text-right w-24">CTR</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedAnalytics.map((row, i) => {
                      const matchedListing = listings.find((l) => l.listingId === row.listingId);
                      const title = matchedListing?.title || matchedListing?.sku || row.listingId || "—";
                      const views = getViews(row);
                      return (
                      <tr key={row.listingId || i} className="border-t border-slate-100 hover:bg-slate-50/50">
                        <td className="px-4 py-3">
                          <div className="font-medium text-slate-900 text-sm leading-snug max-w-xs truncate">
                            {title}
                          </div>
                          {row.listingId && (
                            <a
                              href={`https://www.ebay.com/itm/${row.listingId}`}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-xs text-blue-600 hover:text-blue-800 mt-0.5"
                            >
                              <ExternalLink className="h-3 w-3" />{row.listingId}
                            </a>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right tabular-nums text-slate-900">
                          {row.impressions != null ? row.impressions.toLocaleString() : "—"}
                        </td>
                        <td className="px-4 py-3 text-right tabular-nums text-slate-900">
                          {views != null ? views.toLocaleString() : "—"}
                        </td>
                        <td className="px-4 py-3 text-right tabular-nums text-slate-500">
                          {row.ctr != null ? `${(row.ctr * 100).toFixed(1)}%` : "—"}
                        </td>
                      </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Section>
          );
        })()}

        {/* ── Policies ── */}
        {activeTab === "policies" && (
          <div className="grid md:grid-cols-3 gap-4">
            {[
                { key: "fulfillmentPolicies", label: "Fulfillment Policies", idField: "fulfillmentPolicyId" },
                { key: "paymentPolicies", label: "Payment Policies", idField: "paymentPolicyId" },
                { key: "returnPolicies", label: "Return Policies", idField: "returnPolicyId" },
              ].map(({ key, label, idField }) => (
                <Section key={key} title={label} loading={loadingPolicies}>
                  <div className="p-4 space-y-3">
                    {policies?.notEligible ? (
                      <div className="space-y-2">
                        <p className="text-sm text-slate-700 font-medium">
                          {policies.message || "Business Policies not enabled. Go to eBay Seller Hub → Account → Business Policies to opt in."}
                        </p>
                        <a
                          href={policies.optInUrl || "https://www.bizpolicies.ebay.com/"}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-block text-xs text-blue-600 hover:text-blue-800 underline"
                        >
                          Open Business Policies on eBay →
                        </a>
                      </div>
                    ) : !policies ? (
                      <div className="space-y-3">
                        <p className="text-xs text-slate-500 leading-relaxed">
                          Enable Business Policies in your eBay seller account settings to use this feature.
                        </p>
                        <button
                          onClick={fetchPolicies}
                          className="text-xs text-blue-600 hover:text-blue-800"
                        >
                          Load policies
                        </button>
                      </div>
                    ) : (
                      <>
                        {((policies as any)[key] || []).map((p: any, i: number) => (
                          <div key={i} className="border border-slate-200 rounded-xl p-3 text-sm">
                            <div className="font-medium text-slate-900">{p.name || fmt(p[idField])}</div>
                            <div className="text-xs text-slate-500 mt-0.5">{p[idField] || "—"}</div>
                            {p.marketplaceId && <div className="text-xs text-slate-400 mt-0.5">{p.marketplaceId}</div>}
                          </div>
                        ))}
                        {((policies as any)[key] || []).length === 0 && (
                          <div className="text-sm text-slate-500">
                            No policies found.{" "}
                            <a
                              href="https://www.bizpolicies.ebay.com/"
                              target="_blank"
                              rel="noreferrer"
                              className="text-blue-600 hover:text-blue-800"
                            >
                              Enable Business Policies
                            </a>{" "}
                            in your eBay seller account settings.
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </Section>
              ))}
          </div>
        )}

      </div>
    </Layout>
  );
}
