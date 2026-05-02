import { useEffect, useRef, useState, useCallback, useMemo } from "react";
import { Layout } from "@/components/Layout";
import {
  Camera, X, ExternalLink, Trash2,
  AlertTriangle, CheckCircle2, Loader2, Upload, RefreshCw,
  Package, Image as ImageIcon, Sheet, Eye, Info,
} from "lucide-react";

// ─── Types ───────────────────────────────────────────────────────────────────

type Variation = { name: string; price?: number | null; options?: Record<string, string>; inStock?: boolean; sku?: string; images?: string[] };
type PriceBreakdown = {
  listPrice?: number; totalCost?: number; ebayFee?: number;
  promotedFee?: number; promotedRate?: number; totalFees?: number;
  netAfterFees?: number; profit?: number; margin?: number;
};
type DemandDetails = {
  sold7d?: number; sold30d?: number; avgPrice?: string;
  marketTotalSold?: number; activeListingCount?: number;
  debug?: any; priceNotes?: string[];
  exampleTitles?: string[];
  dataSource?: string;
  countMatch?: string;
};

type Product = {
  id: number;
  originalUrl: string;
  title: string;
  ebayTitle?: string;
  supplierPrice?: string;
  listingPrice?: string;
  supplierCost?: string;
  totalCost?: string;
  profit?: string;
  profitMargin?: string;
  priceBreakdown?: PriceBreakdown;
  description?: string;
  supplierDescription?: string;
  images?: string[];
  coverImageProcessed?: string;
  inStock?: boolean;
  variations?: Variation[];
  demandScore?: string;
  demandDetails?: DemandDetails;
  seoTitleStatus?: string;
  seoTitleLastUpdated?: string;
  seoTitleDebug?: any;
  imageDebug?: any;
  categoryId?: string;
  categoryName?: string;
  brand?: string;
  color?: string;
  type?: string;
  connectivity?: string;
  quantity?: number;
  promotedRate?: number;
  status?: string;
  ebayStatus?: string;
  ebayListingId?: string;
  ebaySku?: string;
  storeKey?: string;
};

// ─── Helpers ─────────────────────────────────────────────────────────────────

const _IMG_EXTS = new Set([".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".tiff", ".tif"]);

function _isImageUrl(url: string): boolean {
  try {
    const path = new URL(url).pathname.toLowerCase();
    const ext = path.slice(path.lastIndexOf("."));
    // If no extension or a recognised image extension, allow it through
    return !ext || ext === "." || _IMG_EXTS.has(ext);
  } catch {
    return true; // can't parse — let the proxy decide
  }
}

/** Route all supplier image URLs through the server-side proxy to avoid CORS blocks.
 *  Skips font files (.woff, .ttf, .eot, .woff2) and other non-image assets. */
function proxyImg(url?: string): string {
  if (!url) return "";
  // Already a data URI (bg-removed cover) or already proxied — pass through
  if (url.startsWith("data:") || url.startsWith("/api/image/proxy")) return url;
  // Don't proxy non-image files (fonts, scripts, etc.)
  if (!_isImageUrl(url)) return "";
  return `/api/image/proxy?url=${encodeURIComponent(url)}`;
}

const fmt = (v: any) => (v === null || v === undefined || v === "" ? "—" : String(v));
const toNum = (v: any): number | null => {
  if (v == null) return null;
  const n = Number(String(v).replace(/[^0-9.]/g, ""));
  return Number.isFinite(n) ? n : null;
};

function demandColor(s?: string) {
  const l = (s || "").toLowerCase();
  if (l === "high") return "bg-emerald-50 text-emerald-700 ring-emerald-200";
  if (l === "medium") return "bg-amber-50 text-amber-700 ring-amber-200";
  if (l === "low") return "bg-red-50 text-red-700 ring-red-200";
  if (l === "no demand") return "bg-slate-100 text-slate-500 ring-slate-200";
  if (l === "pending" || l === "running") return "bg-blue-50 text-blue-600 ring-blue-200";
  return "bg-slate-100 text-slate-600 ring-slate-200";
}

function seoBadgeColor(s?: string) {
  const l = (s || "").toLowerCase();
  if (l === "ready") return "bg-emerald-50 text-emerald-700 ring-emerald-200";
  if (l === "pending" || l === "running") return "bg-blue-50 text-blue-600 ring-blue-200";
  if (l === "no results" || l === "no_results") return "bg-amber-50 text-amber-700 ring-amber-200";
  if (l === "error") return "bg-red-50 text-red-700 ring-red-200";
  return "bg-slate-100 text-slate-600 ring-slate-200";
}

function statusDot(s?: string) {
  if (!s) return "bg-slate-300";
  const l = s.toLowerCase();
  if (l === "published") return "bg-emerald-500";
  if (l === "ready") return "bg-blue-500";
  if (l === "pending") return "bg-amber-500";
  return "bg-slate-400";
}

// ─── Skeleton Loader ─────────────────────────────────────────────────────────

function SkeletonBar({ className = "" }: { className?: string }) {
  return <div className={`animate-pulse bg-slate-200 rounded ${className}`} />;
}

// ─── Demand Score Popup ───────────────────────────────────────────────────────

function DemandPopup({
  score,
  details,
  seoDebug,
  onClose,
}: {
  score?: string;
  details?: DemandDetails;
  seoDebug?: any;
  onClose: () => void;
}) {
  const activeListingCount = details?.activeListingCount ?? 0;
  const marketTotalSold = details?.marketTotalSold ?? details?.sold30d ?? 0;
  const avgPrice = details?.avgPrice || "";
  const dataSource = details?.dataSource || "";
  const blockedSupplier = dataSource === "supplier_blocked";
  const isCompetitionProxy = dataSource === "active_listings_competition";
  // Backend now provides a precise sourceLabel for every dataSource —
  // fall back to a generic eBay label if it's missing for any reason.
  const sourceLabel =
    (details?.debug as any)?.sourceLabel ||
    (blockedSupplier ? "Unable to assess demand — supplier page blocked from this server" :
     isCompetitionProxy ? "via Browse API (active listings — competition proxy, not confirmed sales)" :
     "via eBay sold listings");

  // Prefer the example titles the demand scrape returned (real sold-listing
  // titles for this query). Fall back to SEO candidate titles only if the
  // demand scrape didn't surface any.
  let exampleTitles: string[] = Array.isArray(details?.exampleTitles)
    ? details!.exampleTitles!.filter((t) => typeof t === "string" && t.trim()).slice(0, 5)
    : [];
  if (exampleTitles.length === 0 && seoDebug?.candidates) {
    for (const c of seoDebug.candidates.slice(0, 8)) {
      if (c.title && exampleTitles.length < 5) {
        exampleTitles.push(c.title);
      }
    }
  }

  const scoreLabel = (() => {
    const l = (score || "").toLowerCase();
    if (blockedSupplier) {
      return "Demand unavailable — supplier page blocked";
    }
    const countMatch = details?.countMatch || "";
    const activeCount = countMatch ? ` (${countMatch} active listings)` : "";
    const sellers = activeListingCount > 0 ? `${activeListingCount} active sellers competing` : "few active sellers";
    const soldLabel = marketTotalSold > 0 ? `, ${marketTotalSold.toLocaleString()} units sold lifetime` : "";
    if (l === "high") return `High demand — ${sellers}${soldLabel}`;
    if (l === "medium") return `Medium demand — ${sellers}${soldLabel}`;
    if (l === "low") return `Low demand — ${sellers}${soldLabel}`;
    if (l === "no demand") return "No demand — no similar active listings found";
    return score || "Unknown";
  })();

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" onClick={onClose}>
      <div className="absolute inset-0 bg-black/30" />
      <div
        className="relative bg-white rounded-2xl shadow-2xl w-full max-w-sm mx-4 p-5 space-y-4 z-10"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="text-xs font-semibold text-slate-500 uppercase tracking-wider mb-1">Demand Analysis</div>
            <div className="text-sm font-medium text-slate-800">{scoreLabel}</div>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600 flex-shrink-0 mt-0.5">
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Stats grid (suppressed when supplier was blocked — no real data) */}
        {!blockedSupplier && (
          <>
            <div className="grid grid-cols-3 gap-2">
              {[
                { label: "Active Listings", value: activeListingCount > 0 ? activeListingCount.toLocaleString() : "—" },
                { label: "Market Sold (lifetime)", value: marketTotalSold > 0 ? marketTotalSold.toLocaleString() : "—" },
                { label: "Avg Price", value: avgPrice ? `$${avgPrice}` : "—" },
              ].map(({ label, value }) => (
                <div key={label} className="bg-slate-50 rounded-xl p-3 text-center">
                  <div className="text-xs text-slate-500">{label}</div>
                  <div className="text-sm font-semibold text-slate-800 mt-0.5">{value}</div>
                </div>
              ))}
            </div>
            <div className="text-[10px] text-slate-400 leading-relaxed">
              Data via eBay Browse API. For precise 30-day sales data, Marketplace Insights API access required.
            </div>
          </>
        )}

        {/* Blocked-supplier explanation */}
        {blockedSupplier && (
          <div className="text-xs text-slate-600 leading-relaxed bg-amber-50 border border-amber-200 rounded-xl p-3">
            The supplier page could not be read from this server (datacenter IPs are
            commonly blocked by Walmart, Amazon, Etsy, and Alibaba). Re-analyze this
            URL from a residential IP, or paste the product details manually, to
            generate an accurate demand score.
          </div>
        )}

        {/* Example titles */}
        {!blockedSupplier && exampleTitles.length > 0 && (
          <div>
            <div className="text-xs font-semibold text-slate-700 mb-1.5">{isCompetitionProxy ? "Similar active listings" : "Similar sold listings"}</div>
            <ul className="space-y-1">
              {exampleTitles.map((t, i) => (
                <li key={i} className="text-xs text-slate-600 leading-snug truncate" title={t}>• {t}</li>
              ))}
            </ul>
          </div>
        )}

        {/* Data source */}
        {sourceLabel && (
          <div className="text-[10px] text-slate-400">Data source: {sourceLabel}</div>
        )}
      </div>
    </div>
  );
}

// ─── Image Picker Modal ───────────────────────────────────────────────────────

function ImagePickerModal({
  images,
  current,
  onSelect,
  onClose,
}: {
  images: string[];
  current: string;
  onSelect: (url: string) => void;
  onClose: () => void;
}) {
  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <div
        className="bg-white rounded-2xl shadow-xl w-full max-w-xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200">
          <span className="font-semibold text-slate-900">Choose Cover Photo</span>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="p-4 grid grid-cols-4 gap-3 max-h-[420px] overflow-y-auto">
          {images.map((url, i) => (
            <button
              key={i}
              onClick={() => { onSelect(url); onClose(); }}
              className={`relative rounded-xl overflow-hidden aspect-square border-2 transition-all ${
                url === current ? "border-slate-900" : "border-transparent hover:border-slate-300"
              }`}
            >
              <img src={proxyImg(url)} className="w-full h-full object-cover" alt="" />
              {url === current && (
                <div className="absolute inset-0 bg-slate-900/20 flex items-center justify-center">
                  <CheckCircle2 className="h-5 w-5 text-white" />
                </div>
              )}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

// ─── Profit Breakdown Popup ───────────────────────────────────────────────────

function ProfitBreakdownPopup({
  breakdown,
  promotedRate,
  onClose,
}: {
  breakdown?: PriceBreakdown;
  promotedRate?: number;
  onClose: () => void;
}) {
  if (!breakdown?.listPrice) return null;
  const b = breakdown;
  const effPromotedRate = b.promotedRate ?? (promotedRate ?? 8);
  const rows: Array<{ label: string; value: string; style: "normal" | "neg" | "pos" | "total"; divider?: boolean }> = [
    { label: "List Price", value: `$${(b.listPrice || 0).toFixed(2)}`, style: "normal" },
    { label: "− Total Cost", value: `$${(b.totalCost || 0).toFixed(2)}`, style: "neg" },
    { label: `− eBay Fee (13.6% + $0.40)`, value: `$${(b.ebayFee || 0).toFixed(2)}`, style: "neg" },
    { label: `− Promoted Ads (${effPromotedRate}%)`, value: `$${(b.promotedFee || 0).toFixed(2)}`, style: "neg", divider: true },
    { label: "= Net Profit", value: `$${(b.profit || 0).toFixed(2)}`, style: (b.profit || 0) > 0 ? "pos" : "neg", divider: false },
    { label: "Margin", value: `${(b.margin || 0).toFixed(1)}%`, style: (b.margin || 0) >= 20 ? "pos" : "normal" },
  ];
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" onClick={onClose}>
      <div className="absolute inset-0 bg-black/30" />
      <div
        className="relative bg-white rounded-2xl shadow-2xl w-full max-w-xs mx-4 p-5 z-10"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between mb-3">
          <div className="text-xs font-semibold text-slate-500 uppercase tracking-wider">Profit Breakdown</div>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="divide-y divide-slate-100">
          {rows.map((r, i) => (
            <div
              key={i}
              className={`flex justify-between py-1.5 text-xs ${r.divider ? "border-t-2 border-slate-200 pt-2 mt-1" : ""}`}
            >
              <span className="text-slate-500">{r.label}</span>
              <span className={
                r.style === "pos" ? "font-semibold text-emerald-700" :
                r.style === "neg" ? "text-red-600" :
                "font-semibold text-slate-900"
              }>{r.value}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

// ─── Product Row ──────────────────────────────────────────────────────────────

// Variation modes:
//   "all"    — Mode A: one eBay listing covering all variations
//   "single" — Mode B: one eBay listing for a specific selected variation
//   "each"   — Mode C: each variation becomes its own eBay listing
type VarMode = "all" | "single" | "each";

function ProductRow({
  p,
  selected,
  onToggle,
  onDelete,
  onPublish,
  onUpdateCover,
  onRemoveBg,
  onFieldChange,
  publishing,
}: {
  p: Product;
  selected: boolean;
  onToggle: () => void;
  onDelete: () => void;
  onPublish: (variationMode: VarMode, selectedVarIdx: number) => void;
  onUpdateCover: (url: string) => void;
  onRemoveBg: () => void;
  onFieldChange: (field: string, value: any) => void;
  publishing: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const [showPicker, setShowPicker] = useState(false);
  const [showBreakdown, setShowBreakdown] = useState(false);
  const [showDemandPopup, setShowDemandPopup] = useState(false);
  const [editTitle, setEditTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState(p.ebayTitle || p.title || "");
  const [editDesc, setEditDesc] = useState(false);
  const [descDraft, setDescDraft] = useState(p.description || "");
  const [editPrice, setEditPrice] = useState(false);
  const [priceDraft, setPriceDraft] = useState(p.listingPrice || "");
  // Preview modal — editable list price with live recalc
  const [previewPriceDraft, setPreviewPriceDraft] = useState(p.listingPrice || "");
  const [previewPriceEditing, setPreviewPriceEditing] = useState(false);
  const suggestedPrice = p.listingPrice || "";
  // Keep preview draft in sync when product updates from polling (unless user is editing)
  useEffect(() => {
    if (!previewPriceEditing) setPreviewPriceDraft(p.listingPrice || "");
  }, [p.listingPrice, previewPriceEditing]);
  // Three-mode variation toggle
  const [varMode, setVarMode] = useState<VarMode>("all");
  // Selected variation index — only relevant in Mode B (single)
  const [selectedVarIdx, setSelectedVarIdx] = useState<number>(0);
  // Cover image picker — which thumbnail is selected in the preview modal
  const [selectedImgIdx, setSelectedImgIdx] = useState(0);

  const hasVariations = (p.variations?.length || 0) > 0;
  const selectedVar = hasVariations ? (p.variations?.[selectedVarIdx] ?? null) : null;
  // Mode B: show variation-specific images if they exist; otherwise fall back to product images
  const activeImages: string[] = (
    varMode === "single" && selectedVar?.images?.length
      ? selectedVar.images
      : p.images
  ) || [];

  // In "single" variation mode with variation-specific images, don't use bg-removed cover
  // (it was removed from the main product image, not the variation image)
  const useProcessedCover = p.coverImageProcessed?.startsWith("data:") &&
    !(varMode === "single" && selectedVar?.images?.length);
  const coverImg = useProcessedCover
    ? p.coverImageProcessed!
    : proxyImg(activeImages[0]);

  const allImages = activeImages;
  // Reset picker index when image set changes (variation switch, new product)
  useEffect(() => { setSelectedImgIdx(0); }, [allImages.length]);
  const isPublished = p.ebayStatus === "published";

  return (
    <>
      <tr className="border-t border-slate-100 hover:bg-slate-50/50 transition-colors">
        {/* Checkbox */}
        <td className="p-3 w-10">
          <input type="checkbox" checked={selected} onChange={onToggle} className="rounded" />
        </td>

        {/* Cover Image */}
        <td className="p-3 w-24">
          <div className="relative group w-16 h-16">
            {coverImg ? (
              <img src={coverImg} className="w-16 h-16 rounded-xl object-cover border border-slate-200 shadow-sm" alt="" onError={(e) => { (e.target as HTMLImageElement).style.display = "none"; }} />
            ) : (
              <div className="w-16 h-16 rounded-xl bg-slate-100 border border-slate-200 flex items-center justify-center">
                <ImageIcon className="h-5 w-5 text-slate-400" />
              </div>
            )}
            {allImages.length > 1 && (
              <button
                className="absolute inset-0 rounded-xl bg-black/50 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center"
                onClick={() => setShowPicker(true)}
                title="Change cover photo"
              >
                <Camera className="h-4 w-4 text-white" />
              </button>
            )}
            <div className={`absolute -top-1 -right-1 h-2.5 w-2.5 rounded-full border-2 border-white ${statusDot(p.status)}`} />
          </div>
          {!p.coverImageProcessed && coverImg && (
            <button
              className="mt-1 text-[10px] text-slate-500 hover:text-slate-800 block"
              onClick={onRemoveBg}
              title="Remove background"
            >
              Remove BG
            </button>
          )}
          {p.coverImageProcessed && (
            <span className="mt-1 text-[10px] text-emerald-600 block">BG removed</span>
          )}
        </td>

        {/* Product Info */}
        <td className="p-3 min-w-[300px]">
          {(() => {
            const seoStatus = (p.seoTitleStatus || "").toLowerCase();
            const isTitlePending = seoStatus === "pending" || seoStatus === "running";
            if (isTitlePending && !editTitle) {
              return (
                <div className="space-y-1.5">
                  <div className="h-4 animate-pulse bg-slate-200 rounded w-4/5" />
                  <div className="h-3 animate-pulse bg-slate-100 rounded w-3/5" />
                </div>
              );
            }
            return editTitle ? (
              <div className="flex gap-2">
                <input
                  autoFocus
                  className="flex-1 text-sm border border-slate-300 rounded-lg px-2 py-1 focus:outline-none focus:ring-2 focus:ring-slate-300"
                  value={titleDraft}
                  onChange={(e) => setTitleDraft(e.target.value)}
                  onBlur={() => { setEditTitle(false); if (titleDraft !== p.ebayTitle) onFieldChange("ebayTitle", titleDraft); }}
                  onKeyDown={(e) => { if (e.key === "Enter") { setEditTitle(false); onFieldChange("ebayTitle", titleDraft); } if (e.key === "Escape") { setEditTitle(false); setTitleDraft(p.ebayTitle || ""); } }}
                />
              </div>
            ) : (
              <div
                className="font-medium text-slate-900 text-sm leading-snug cursor-pointer hover:text-slate-600"
                onClick={() => { setTitleDraft(p.ebayTitle || p.title || ""); setEditTitle(true); }}
                title="Click to edit eBay title"
              >
                {p.ebayTitle || p.title}
              </div>
            );
          })()}

          <div className="mt-1 flex items-center gap-2 flex-wrap">
            <a
              href={p.originalUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-800"
            >
              <ExternalLink className="h-3 w-3" />Supplier
            </a>
            {p.inStock === false && (
              <span className="inline-flex items-center gap-1 text-xs text-amber-600 font-medium">
                <AlertTriangle className="h-3 w-3" />Out of Stock
              </span>
            )}
            {p.variations && p.variations.length > 0 && (
              <span className="text-xs text-slate-500">{p.variations.length} variants</span>
            )}
            {p.ebayListingId && (
              <a
                href={`https://www.ebay.com/itm/${p.ebayListingId}`}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-xs text-blue-600 hover:text-blue-800"
              >
                <ExternalLink className="h-3 w-3" />eBay
              </a>
            )}
          </div>

          {/* Variation mode toggle — only shown when product has variations */}
          {hasVariations && (
            <div className="mt-1.5 space-y-1.5">
              <div className="flex items-center gap-1 flex-wrap">
                {(
                  [
                    { mode: "all" as VarMode, label: "All variations", title: "One eBay listing covering all variations" },
                    { mode: "single" as VarMode, label: "One variation", title: "One eBay listing for a specific variation" },
                    { mode: "each" as VarMode, label: "Each separately", title: "Each variation as its own eBay listing" },
                  ] as const
                ).map(({ mode, label, title }) => (
                  <button
                    key={mode}
                    className={`px-2 py-0.5 rounded text-[11px] font-medium border transition-colors ${varMode === mode ? "bg-slate-900 text-white border-slate-900" : "bg-white text-slate-600 border-slate-200 hover:border-slate-400"}`}
                    onClick={() => setVarMode(mode)}
                    title={title}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {/* Variation selector — only in Mode B (single specific variation) */}
              {varMode === "single" && p.variations!.length > 0 && (
                <select
                  className="text-[11px] border border-slate-200 rounded px-1.5 py-0.5 text-slate-700 bg-white max-w-[220px] truncate"
                  value={selectedVarIdx}
                  onChange={(e) => setSelectedVarIdx(Number(e.target.value))}
                  title="Select variation — images update to match"
                >
                  {p.variations!.map((v, i) => (
                    <option key={i} value={i}>{v.name || `Variation ${i + 1}`}</option>
                  ))}
                </select>
              )}
            </div>
          )}

        </td>

        {/* Pricing */}
        {(() => {
          const seoStatus = (p.seoTitleStatus || "").toLowerCase();
          const isPricePending = (seoStatus === "pending" || seoStatus === "running") && !p.listingPrice;
          return (
            <td className="p-3 w-28 text-right">
              {isPricePending ? (
                <div className="flex flex-col items-end gap-1">
                  <div className="h-4 animate-pulse bg-slate-200 rounded w-16" />
                  <div className="h-2.5 animate-pulse bg-slate-100 rounded w-10" />
                </div>
              ) : editPrice ? (
                <input
                  autoFocus
                  className="w-24 text-sm border border-slate-300 rounded-lg px-2 py-1 text-right focus:outline-none focus:ring-2 focus:ring-slate-300"
                  value={priceDraft}
                  onChange={(e) => setPriceDraft(e.target.value)}
                  onBlur={() => { setEditPrice(false); if (priceDraft !== p.listingPrice) onFieldChange("listingPrice", priceDraft); }}
                  onKeyDown={(e) => { if (e.key === "Enter") { setEditPrice(false); onFieldChange("listingPrice", priceDraft); } if (e.key === "Escape") { setEditPrice(false); } }}
                />
              ) : (
                <div
                  className="text-sm font-semibold text-slate-900 cursor-pointer hover:text-slate-600"
                  onClick={() => { setPriceDraft(p.listingPrice || ""); setEditPrice(true); }}
                  title="Click to edit price"
                >
                  {p.listingPrice ? `$${p.listingPrice}` : "—"}
                </div>
              )}
              {!isPricePending && <div className="text-xs text-slate-500 mt-0.5">list price</div>}
            </td>
          );
        })()}

        <td className="p-3 w-24 text-right">
          <div className="text-sm text-slate-700">{p.totalCost ? `$${p.totalCost}` : "—"}</div>
          <div className="text-xs text-slate-500 mt-0.5">cost</div>
        </td>

        <td className="p-3 w-24 text-right">
          <button
            className={`text-sm font-medium hover:opacity-70 transition-opacity ${toNum(p.profit) && toNum(p.profit)! > 0 ? "text-emerald-700" : "text-slate-700"}`}
            onClick={() => p.priceBreakdown && setShowBreakdown(true)}
            title={p.priceBreakdown ? "Click to see breakdown" : undefined}
          >
            {p.profit ? `$${p.profit}` : "—"}
          </button>
          <div className="text-xs text-slate-500 mt-0.5">{p.profitMargin || "—"} margin</div>
          {p.priceBreakdown && (
            <button
              className="text-[10px] text-slate-400 hover:text-slate-600 mt-0.5"
              onClick={() => setShowBreakdown(true)}
            >
              breakdown
            </button>
          )}
          {showBreakdown && (
            <ProfitBreakdownPopup
              breakdown={p.priceBreakdown}
              promotedRate={p.promotedRate}
              onClose={() => setShowBreakdown(false)}
            />
          )}
        </td>

        {/* Demand */}
        <td className="p-3 w-24 text-center">
          {(() => {
            const d = (p.demandScore || "").toLowerCase();
            const isPending = d === "pending" || d === "running";
            return isPending ? (
              <div className="flex justify-center">
                <div className="h-5 animate-pulse bg-slate-200 rounded-full w-16" />
              </div>
            ) : (
              <>
                <button
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium ring-1 cursor-pointer hover:opacity-80 transition-opacity ${demandColor(p.demandScore)}`}
                  onClick={() => setShowDemandPopup(true)}
                  title="Click for demand details"
                >
                  {p.demandScore || "—"}
                  <Info className="h-3 w-3 opacity-60" />
                </button>
                {showDemandPopup && (
                  <DemandPopup
                    score={p.demandScore}
                    details={p.demandDetails}
                    seoDebug={p.seoTitleDebug}
                    onClose={() => setShowDemandPopup(false)}
                  />
                )}
              </>
            );
          })()}
        </td>

        {/* SEO */}
        <td className="p-3 w-24 text-center">
          {(() => {
            const s = (p.seoTitleStatus || "").toLowerCase();
            const isPending = s === "pending" || s === "running";
            return isPending ? (
              <div className="flex justify-center">
                <div className="h-5 animate-pulse bg-slate-200 rounded-full w-16" />
              </div>
            ) : (
              <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium ring-1 ${seoBadgeColor(p.seoTitleStatus)}`}>
                {p.seoTitleStatus || "—"}
              </span>
            );
          })()}
        </td>

        {/* Actions */}
        <td className="p-3 w-28 text-right">
          <div className="flex items-center justify-end gap-1.5">
            <button
              className={`px-3 py-1.5 rounded-lg text-white text-xs font-semibold disabled:opacity-40 flex items-center gap-1 shadow-sm transition-colors ${isPublished ? "bg-emerald-600 hover:bg-emerald-700" : "bg-blue-600 hover:bg-blue-700"}`}
              onClick={() => onPublish(varMode, selectedVarIdx)}
              disabled={publishing || isPublished}
              title={isPublished ? "Already published to eBay" : "Publish to eBay"}
            >
              {publishing ? <Loader2 className="h-3 w-3 animate-spin" /> : <Upload className="h-3 w-3" />}
              {isPublished ? "Live" : "Publish"}
            </button>
            <button
              className="p-1.5 rounded-lg border border-slate-200 bg-white text-slate-500 hover:text-red-600 hover:border-red-200"
              onClick={onDelete}
              title="Delete"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
            <button
              className="px-2 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-600 hover:text-slate-900 hover:border-slate-300 text-xs font-medium flex items-center gap-1"
              onClick={() => setExpanded((v) => !v)}
              title="Preview listing"
            >
              <Eye className="h-3.5 w-3.5" />
              Preview
            </button>
          </div>
        </td>
      </tr>

      {/* (breakdown popup is rendered inline in the profit cell) */}

      {/* Preview Listing Modal — full-screen overlay */}
      {expanded && (
        <tr>
          <td colSpan={7} className="p-0">
            <div className="fixed inset-0 bg-black/50 flex items-start justify-center z-50 p-4 overflow-y-auto" onClick={() => setExpanded(false)}>
              <div
                className="bg-white rounded-2xl shadow-2xl w-full max-w-4xl my-4 overflow-hidden"
                onClick={(e) => e.stopPropagation()}
              >
                {/* Modal header */}
                <div className="flex items-center justify-between px-6 py-4 border-b border-slate-200">
                  <span className="font-semibold text-slate-900 text-base">Preview Listing</span>
                  <button onClick={() => setExpanded(false)} className="text-slate-400 hover:text-slate-600">
                    <X className="h-5 w-5" />
                  </button>
                </div>

                {/* Modal body — two columns */}
                <div className="flex flex-col md:flex-row gap-0 divide-y md:divide-y-0 md:divide-x divide-slate-200">
                  {/* LEFT: Images (40%) */}
                  <div className="md:w-2/5 p-5 space-y-3">
                    {/* Large cover photo — shows selected thumbnail */}
                    <div className="aspect-square w-full rounded-xl overflow-hidden bg-slate-100 border border-slate-200">
                      {allImages[0] ? (
                        <img
                          src={useProcessedCover && selectedImgIdx === 0
                            ? p.coverImageProcessed!
                            : proxyImg(allImages[selectedImgIdx] ?? allImages[0])}
                          className="w-full h-full object-cover"
                          alt=""
                        />
                      ) : (
                        <div className="w-full h-full flex items-center justify-center">
                          <ImageIcon className="h-12 w-12 text-slate-300" />
                        </div>
                      )}
                    </div>
                    {/* Scrollable image strip — click to select cover */}
                    {allImages.length > 1 && (
                      <div className="flex gap-2 overflow-x-auto pb-1">
                        {allImages.map((imgUrl, i) => (
                          <img
                            key={i}
                            src={proxyImg(imgUrl)}
                            onClick={() => setSelectedImgIdx(i)}
                            className={`h-14 w-14 flex-shrink-0 rounded-lg object-cover cursor-pointer border-2 transition-colors ${
                              i === selectedImgIdx
                                ? "border-slate-900"
                                : "border-slate-200 hover:border-slate-400"
                            }`}
                            alt=""
                          />
                        ))}
                      </div>
                    )}
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => setShowPicker(true)}
                        className="text-xs px-2.5 py-1 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                      >
                        Change Cover Photo
                      </button>
                      {p.coverImageProcessed ? (
                        <span className="inline-flex items-center gap-1 text-xs text-emerald-600 font-medium px-2 py-1 bg-emerald-50 rounded-full">
                          <CheckCircle2 className="h-3 w-3" /> BG Removed ✓
                        </span>
                      ) : (
                        allImages.length > 0 && (
                          <button
                            type="button"
                            onClick={onRemoveBg}
                            className="text-xs px-2.5 py-1 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                          >
                            Remove BG
                          </button>
                        )
                      )}
                    </div>
                  </div>

                  {/* RIGHT: Listing details (60%) */}
                  <div className="md:w-3/5 p-5 space-y-4">
                    {/* Editable title */}
                    {editTitle ? (
                      <input
                        autoFocus
                        className="w-full text-base font-semibold border border-slate-300 rounded-lg px-3 py-2 focus:outline-none focus:ring-2 focus:ring-slate-300 text-slate-900"
                        value={titleDraft}
                        onChange={(e) => setTitleDraft(e.target.value)}
                        onBlur={() => { setEditTitle(false); if (titleDraft !== p.ebayTitle) onFieldChange("ebayTitle", titleDraft); }}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") { setEditTitle(false); onFieldChange("ebayTitle", titleDraft); }
                          if (e.key === "Escape") { setEditTitle(false); setTitleDraft(p.ebayTitle || ""); }
                        }}
                      />
                    ) : (
                      <div
                        className="text-base font-semibold text-slate-900 cursor-pointer hover:text-slate-600 leading-snug"
                        onClick={() => { setTitleDraft(p.ebayTitle || p.title || ""); setEditTitle(true); }}
                        title="Click to edit eBay title"
                      >
                        {p.ebayTitle || p.title || "—"}
                      </div>
                    )}
                    <div className="text-xs text-slate-500">h33mjewelry  ·  100% positive feedback</div>

                    {/* Price / Cost / Profit — List Price is editable, profit/margin recalc live */}
                    {(() => {
                      const livePrice = toNum(previewPriceDraft) ?? toNum(p.listingPrice) ?? 0;
                      const cost = toNum(p.totalCost) ?? 0;
                      // eBay fee 13.6% + $0.40, promoted 8% default
                      const promotedRate = (p.promotedRate ?? 8) / 100;
                      const ebayFee = livePrice * 0.136 + 0.40;
                      const promotedFee = livePrice * promotedRate;
                      const liveProfit = livePrice - ebayFee - promotedFee - cost;
                      const liveMargin = livePrice > 0 ? (liveProfit / livePrice * 100) : 0;
                      return (
                        <>
                          <div className="grid grid-cols-3 gap-3">
                            {/* Editable List Price */}
                            <div className="bg-slate-50 rounded-xl p-3">
                              <div className="text-[10px] text-slate-500 uppercase tracking-wider">List Price</div>
                              {previewPriceEditing ? (
                                <input
                                  autoFocus
                                  className="w-full text-sm font-semibold text-slate-900 border border-slate-300 rounded px-1 py-0.5 focus:outline-none focus:ring-1 focus:ring-slate-400 bg-white mt-0.5"
                                  value={previewPriceDraft}
                                  onChange={(e) => setPreviewPriceDraft(e.target.value)}
                                  onBlur={() => {
                                    setPreviewPriceEditing(false);
                                    if (previewPriceDraft !== p.listingPrice) {
                                      onFieldChange("listingPrice", previewPriceDraft);
                                    }
                                  }}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") { setPreviewPriceEditing(false); onFieldChange("listingPrice", previewPriceDraft); }
                                    if (e.key === "Escape") { setPreviewPriceEditing(false); setPreviewPriceDraft(p.listingPrice || ""); }
                                  }}
                                />
                              ) : (
                                <div
                                  className="text-sm font-semibold mt-0.5 text-slate-900 cursor-pointer hover:text-blue-700"
                                  onClick={() => { setPreviewPriceDraft(p.listingPrice || ""); setPreviewPriceEditing(true); }}
                                  title="Click to edit list price"
                                >
                                  {livePrice > 0 ? `$${livePrice.toFixed(2)}` : "—"}
                                </div>
                              )}
                              {suggestedPrice && suggestedPrice !== previewPriceDraft && (
                                <div className="text-[9px] text-slate-400 mt-0.5">Suggested: ${suggestedPrice}</div>
                              )}
                            </div>
                            <div className="bg-slate-50 rounded-xl p-3">
                              <div className="text-[10px] text-slate-500 uppercase tracking-wider">Total Cost</div>
                              <div className="text-sm font-semibold mt-0.5 text-slate-900">{p.totalCost ? `$${p.totalCost}` : "—"}</div>
                            </div>
                            <div className="bg-slate-50 rounded-xl p-3">
                              <div className="text-[10px] text-slate-500 uppercase tracking-wider">Profit</div>
                              <div className={`text-sm font-semibold mt-0.5 ${liveProfit > 0 ? "text-emerald-700" : "text-red-600"}`}>
                                {livePrice > 0 ? `$${liveProfit.toFixed(2)}` : "—"}
                              </div>
                            </div>
                          </div>
                          <div className="text-xs text-slate-400">or Best Offer</div>
                          {livePrice > 0 && (
                            <div className="text-xs text-slate-500">
                              Margin: <span className={`font-medium ${liveMargin >= 20 ? "text-emerald-700" : "text-amber-600"}`}>{liveMargin.toFixed(1)}%</span>
                              <span className="text-slate-400 ml-2">(live — adjust price above)</span>
                            </div>
                          )}
                        </>
                      );
                    })()}

                    {/* Item Specifics */}
                    <div>
                      <div className="text-xs font-semibold text-slate-700 mb-2">Item Specifics</div>
                      <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                        {[
                          ["Condition", "New with packaging"],
                          ["Shipping", "Free (USPS Ground Advantage)"],
                          ...([
                            ["Category", p.categoryName || p.categoryId],
                            ["Brand", p.brand],
                            ["Color", p.color],
                            ["Type", p.type],
                            ["SKU", p.ebaySku],
                          ].filter(([, v]) => v && v !== "Does Not Apply" && v !== "Unbranded") as [string, string][]),
                        ].map(([k, v]) => (
                          <div key={k} className="flex gap-2">
                            <span className="text-slate-500 w-20 flex-shrink-0">{k}</span>
                            <span className="text-slate-700 font-medium">{v}</span>
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* Variations as pills */}
                    {p.variations && p.variations.length > 0 && (
                      <div>
                        <div className="text-xs font-semibold text-slate-700 mb-2">
                          Variations ({p.variations.length})
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {p.variations.slice(0, 16).map((v, i) => (
                            <span
                              key={i}
                              className={`text-xs px-2.5 py-1 rounded-full border font-medium ${
                                v.inStock === false
                                  ? "border-amber-200 text-amber-700 bg-amber-50"
                                  : "border-slate-200 text-slate-700 bg-slate-50"
                              }`}
                            >
                              {v.name}
                            </span>
                          ))}
                          {p.variations.length > 16 && (
                            <span className="text-xs text-slate-400 px-2 py-1">+{p.variations.length - 16} more</span>
                          )}
                        </div>
                      </div>
                    )}

                    {/* Publish Mode — only when product has variations */}
                    {hasVariations && (
                      <div>
                        <div className="text-xs font-semibold text-slate-700 mb-1">Publish Mode</div>
                        <div className="flex items-center gap-1 flex-wrap">
                          {(
                            [
                              { mode: "all" as VarMode, label: "All variations", title: "One eBay listing covering all variations" },
                              { mode: "single" as VarMode, label: "One variation", title: "One eBay listing for a specific variation" },
                              { mode: "each" as VarMode, label: "Each separately", title: "Each variation as its own eBay listing" },
                            ] as const
                          ).map(({ mode, label, title }) => (
                            <button
                              key={mode}
                              type="button"
                              className={`px-2 py-0.5 rounded text-[11px] font-medium border transition-colors ${varMode === mode ? "bg-slate-900 text-white border-slate-900" : "bg-white text-slate-600 border-slate-200 hover:border-slate-400"}`}
                              onClick={() => setVarMode(mode)}
                              title={title}
                            >
                              {label}
                            </button>
                          ))}
                        </div>
                        {varMode === "single" && p.variations!.length > 0 && (
                          <select
                            className="mt-1.5 text-[11px] text-slate-900 border border-slate-200 rounded px-1.5 py-0.5 bg-white max-w-[260px] truncate"
                            value={selectedVarIdx}
                            onChange={(e) => setSelectedVarIdx(Number(e.target.value))}
                            title="Select variation — images update to match"
                          >
                            {p.variations!.map((v, i) => (
                              <option key={i} value={i}>{v.name || `Variation ${i + 1}`}</option>
                            ))}
                          </select>
                        )}
                      </div>
                    )}

                    {/* Promoted Ad Rate, Qty, SKU */}
                    <div className="flex items-end gap-3 flex-wrap">
                      <div>
                        <div className="text-xs font-semibold text-slate-700 mb-1">Promoted Ad Rate (%)</div>
                        <input
                          type="number"
                          min={0}
                          max={20}
                          step={0.5}
                          className="w-20 text-sm text-slate-900 border border-slate-300 rounded-lg px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-slate-300"
                          value={p.promotedRate ?? 8}
                          onChange={(e) => onFieldChange("promotedRate", parseFloat(e.target.value) || 0)}
                        />
                      </div>
                      {p.ebaySku && (
                        <div>
                          <div className="text-xs font-semibold text-slate-700 mb-1">SKU</div>
                          <div className="text-sm text-slate-900 font-mono bg-slate-50 border border-slate-200 rounded-lg px-2 py-1.5">{p.ebaySku}</div>
                        </div>
                      )}
                      <div>
                        <div className="text-xs font-semibold text-slate-700 mb-1">Qty</div>
                        <input
                          type="number"
                          min={0}
                          step={1}
                          className="w-20 text-sm text-slate-900 border border-slate-300 rounded-lg px-2 py-1.5 focus:outline-none focus:ring-2 focus:ring-slate-300"
                          value={p.quantity ?? 3}
                          onChange={(e) => onFieldChange("quantity", parseInt(e.target.value, 10) || 0)}
                        />
                      </div>
                    </div>
                  </div>
                </div>

                {/* Description + Actions (full width) */}
                <div className="px-6 pb-5 pt-4 border-t border-slate-200 space-y-4">
                  <div className="text-xs font-semibold text-slate-700 mb-2">eBay Description</div>
                  {editDesc ? (
                    <textarea
                      autoFocus
                      className="w-full text-xs border border-slate-300 rounded-xl p-3 min-h-[180px] focus:outline-none focus:ring-2 focus:ring-slate-300 font-mono text-slate-900"
                      value={descDraft}
                      onChange={(e) => setDescDraft(e.target.value)}
                      onBlur={() => { setEditDesc(false); if (descDraft !== p.description) onFieldChange("description", descDraft); }}
                    />
                  ) : (
                    <pre
                      className="text-xs text-slate-700 whitespace-pre-wrap font-sans border border-slate-200 rounded-xl p-3 bg-slate-50 cursor-pointer hover:border-slate-300 max-h-[240px] overflow-y-auto"
                      onClick={() => { setDescDraft(p.description || ""); setEditDesc(true); }}
                      title="Click to edit description"
                    >
                      {p.description || "—"}
                    </pre>
                  )}

                  <div className="flex items-center justify-between pt-2">
                    <button
                      onClick={() => setExpanded(false)}
                      className="px-4 py-2 rounded-lg border border-slate-200 text-sm text-slate-600 hover:bg-slate-50"
                    >
                      Close
                    </button>
                    <button
                      className={`px-5 py-2 rounded-lg text-white text-sm font-semibold disabled:opacity-40 flex items-center gap-2 shadow-sm transition-colors ${isPublished ? "bg-emerald-600 hover:bg-emerald-700" : "bg-blue-600 hover:bg-blue-700"}`}
                      onClick={() => { setExpanded(false); onPublish(varMode, selectedVarIdx); }}
                      disabled={isPublished}
                    >
                      <Upload className="h-4 w-4" />
                      {isPublished ? "Already Published" : "Publish to eBay"}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </td>
        </tr>
      )}

      {showPicker && (
        <ImagePickerModal
          images={allImages}
          current={p.images?.[0] || ""}
          onSelect={onUpdateCover}
          onClose={() => setShowPicker(false)}
        />
      )}
    </>
  );
}

// ─── Main Dashboard ───────────────────────────────────────────────────────────

export default function Dashboard() {
  const [products, setProducts] = useState<Product[]>([]);
  const [urlsText, setUrlsText] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [publishingIds, setPublishingIds] = useState<Set<number>>(new Set());
  const [removingBgIds, setRemovingBgIds] = useState<Set<number>>(new Set());
  const [ebayStatus, setEbayStatus] = useState<any>(null);
  const [ebayBusy, setEbayBusy] = useState(false);
  const [sheetsConfigured, setSheetsConfigured] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const pollRef = useRef<number | null>(null);

  const canExport = selectedIds.size > 0;

  // ── URL validation ──
  // SilverPalace works from this datacenter; Walmart/Amazon/Etsy/Alibaba are
  // typically blocked but we still allow analyze (the demand gate handles
  // empty results). Anything else is rejected up front.
  const SUPPORTED_DOMAINS = [
    "walmart.com", "amazon.com", "etsy.com", "alibaba.com",
    "silverpalaceinc.com",
  ];
  const BLOCKED_DOMAINS = ["walmart.com", "amazon.com", "etsy.com", "alibaba.com"];

  type UrlValidation = { line: string; status: "ok" | "warn" | "error"; message?: string };
  const urlValidations: UrlValidation[] = useMemo(() => {
    const lines = urlsText.split("\n").map((l) => l.trim()).filter(Boolean);
    return lines.map((line) => {
      let host = "";
      try {
        host = new URL(line).hostname.toLowerCase().replace(/^www\./, "");
      } catch {
        return { line, status: "error", message: "Not a valid URL" };
      }
      const supported = SUPPORTED_DOMAINS.some((d) => host === d || host.endsWith("." + d) || host.includes(d));
      if (!supported) {
        return {
          line,
          status: "error",
          message: "Supplier not supported. Supported: Amazon, Walmart, Etsy, Alibaba, SilverPalace",
        };
      }
      const blocked = BLOCKED_DOMAINS.some((d) => host === d || host.endsWith("." + d) || host.includes(d));
      if (blocked) {
        return {
          line,
          status: "warn",
          message: "This supplier is often blocked from cloud servers. Results may be limited.",
        };
      }
      return { line, status: "ok" };
    });
  }, [urlsText]);

  const hasInvalidUrl = urlValidations.some((v) => v.status === "error");

  const refreshProducts = useCallback(async (): Promise<Product[]> => {
    try {
      const r = await fetch("/api/products");
      const d = await r.json();
      const arr: Product[] = Array.isArray(d) ? d : [];
      setProducts(arr);
      return arr;
    } catch {
      return [];
    }
  }, []);

  const stopPolling = useCallback(() => {
    if (pollRef.current) { window.clearInterval(pollRef.current); pollRef.current = null; }
  }, []);

  const startPolling = useCallback(() => {
    stopPolling();
    const start = Date.now();
    pollRef.current = window.setInterval(async () => {
      const arr = await refreshProducts();
      if (Date.now() - start > 120000) { stopPolling(); return; }
      const pending = arr.some((p) => {
        const d = (p.demandScore || "").toLowerCase();
        const s = (p.seoTitleStatus || "").toLowerCase();
        return d === "pending" || s === "pending" || s === "running";
      });
      if (!pending) stopPolling();
    }, 2500);
  }, [refreshProducts, stopPolling]);

  const refreshEbayStatus = useCallback(async () => {
    try {
      const r = await fetch("/api/ebay/status");
      setEbayStatus(await r.json());
    } catch { setEbayStatus(null); }
  }, []);

  const checkSheetsStatus = useCallback(async () => {
    try {
      const r = await fetch("/api/sheets/status");
      if (r.ok) {
        const d = await r.json();
        setSheetsConfigured(!!d.configured);
      }
    } catch { }
  }, []);

  useEffect(() => {
    refreshProducts();
    refreshEbayStatus();
    checkSheetsStatus();
    return stopPolling;
  }, []);  // eslint-disable-line

  async function onAnalyze() {
    setError(null);
    const urls = urlsText.split(/\r?\n/).map((u) => u.trim()).filter(Boolean);
    if (!urls.length) { setError("Paste at least one product URL."); return; }

    // Duplicate URL check
    const existingUrls = new Set(products.map((p) => (p.originalUrl || "").trim()));
    const dupes = urls.filter((u) => existingUrls.has(u));
    const newUrls = urls.filter((u) => !existingUrls.has(u));
    if (dupes.length > 0 && newUrls.length === 0) {
      setError(`Already analyzed: ${dupes.join(", ")}`);
      return;
    }
    if (dupes.length > 0) {
      setError(`Skipped ${dupes.length} duplicate URL(s). Analyzing the rest.`);
    }
    if (!newUrls.length) return;

    setLoading(true);
    try {
      const r = await fetch("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ urls: newUrls }),
      });
      const data = await r.json();
      const created: Product[] = Array.isArray(data) ? data : [data];
      setProducts((prev) => [...prev, ...created]);
      startPolling();
      setUrlsText("");
    } catch (e: any) {
      setError(e?.message || "Analyze failed");
    } finally {
      setLoading(false);
    }
  }

  async function deleteProduct(id: number) {
    const r = await fetch(`/api/products/${id}`, { method: "DELETE" });
    if (r.ok) {
      setProducts((prev) => prev.filter((p) => p.id !== id));
      setSelectedIds((prev) => { const n = new Set(prev); n.delete(id); return n; });
    }
  }

  async function deleteSelected() {
    if (selectedIds.size === 0) return;
    const ids = Array.from(selectedIds);
    setProducts((prev) => prev.filter((p) => !selectedIds.has(p.id)));
    setSelectedIds(new Set());
    await fetch("/api/products/delete", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
  }

  async function publishProduct(
    product: Product,
    varMode: VarMode = "all",
    selectedVarIdx: number = 0,
  ) {
    setPublishingIds((prev) => new Set(prev).add(product.id));
    setError(null);
    // Map 3-mode to the backend variationMode param
    // "all" → "single" (one listing, all variations)
    // "single" → "single" + selectedVariationIndex
    // "each" → "each"
    const backendMode = varMode === "each" ? "each" : "single";
    try {
      const r = await fetch("/api/ebay/publish", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          productId: product.id,
          store: product.storeKey || "moissanite",
          promotedRate: product.promotedRate ?? 8,
          variationMode: backendMode,
          selectedVariationIndex: varMode === "single" ? selectedVarIdx : null,
        }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d?.message || "Publish failed");
      setProducts((prev) =>
        prev.map((p) =>
          p.id === product.id
            ? { ...p, ebayStatus: "published", ebayListingId: d.listingId || "", ebaySku: d.sku || "", status: "published" }
            : p
        )
      );
    } catch (e: any) {
      setError(e?.message || "Publish failed");
    } finally {
      setPublishingIds((prev) => { const n = new Set(prev); n.delete(product.id); return n; });
    }
  }

  async function removeBg(product: Product) {
    const imageUrl = product.images?.[0];
    if (!imageUrl) return;
    setRemovingBgIds((prev) => new Set(prev).add(product.id));
    try {
      const r = await fetch("/api/image/remove-bg", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ imageUrl }),
      });
      const d = await r.json();
      if (!r.ok || !d.dataUri) throw new Error(d?.message || "BG removal failed");
      await updateProductField(product.id, "coverImageProcessed", d.dataUri);
    } catch (e: any) {
      setError(e?.message || "Background removal failed");
    } finally {
      setRemovingBgIds((prev) => { const n = new Set(prev); n.delete(product.id); return n; });
    }
  }

  async function updateCover(product: Product, url: string) {
    // Set cover image, then trigger bg removal
    setProducts((prev) => prev.map((p) => p.id === product.id ? { ...p, images: [url, ...(p.images || []).filter((i) => i !== url)] } : p));
    // Also trigger bg removal on the new cover
    setRemovingBgIds((prev) => new Set(prev).add(product.id));
    try {
      const r = await fetch("/api/image/remove-bg", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ imageUrl: url }),
      });
      const d = await r.json();
      if (r.ok && d.dataUri) {
        await updateProductField(product.id, "coverImageProcessed", d.dataUri);
      }
    } catch { }
    finally {
      setRemovingBgIds((prev) => { const n = new Set(prev); n.delete(product.id); return n; });
    }
  }

  async function updateProductField(id: number, field: string, value: any) {
    const r = await fetch(`/api/products/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ [field]: value }),
    });
    if (r.ok) {
      const updated = await r.json();
      setProducts((prev) => prev.map((p) => (p.id === id ? updated : p)));
    }
  }

  async function onExport() {
    const r = await fetch("/api/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: Array.from(selectedIds) }),
    });
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = "ebay_export.csv"; a.click();
    URL.revokeObjectURL(url);
  }

  async function syncToSheets() {
    const ids = selectedIds.size > 0 ? Array.from(selectedIds) : [];
    setSyncing(true);
    setError(null);
    try {
      const r = await fetch("/api/sheets/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d?.message || "Sync failed");
      // Show brief success indication
    } catch (e: any) {
      setError(e?.message || "Google Sheets sync failed");
    } finally {
      setSyncing(false);
    }
  }

  async function connectEbay() {
    setEbayBusy(true);
    try {
      const r = await fetch("/api/ebay/connect", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ store: "moissanite" }),
      });
      const d = await r.json();
      if (!r.ok || !d?.url) throw new Error(d?.message || "Failed");
      window.open(d.url, "_blank", "noopener,noreferrer");
    } catch (e: any) {
      setError(e?.message || "eBay connect failed");
    } finally {
      setEbayBusy(false);
    }
  }

  async function completeManual() {
    const callbackUrl = window.prompt("Paste the full eBay success page URL.");
    if (!callbackUrl) return;
    setEbayBusy(true);
    try {
      const r = await fetch("/api/ebay/connect/manual", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ store: "moissanite", callbackUrl }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d?.message || "Manual connect failed");
      await refreshEbayStatus();
    } catch (e: any) {
      setError(e?.message || "Manual connect failed");
    } finally {
      setEbayBusy(false);
    }
  }

  const pendingCount = products.filter((p) => {
    const d = (p.demandScore || "").toLowerCase();
    const s = (p.seoTitleStatus || "").toLowerCase();
    return d === "pending" || s === "pending" || s === "running";
  }).length;

  return (
    <Layout>
      <div className="p-6 space-y-5 max-w-screen-xl">
        {/* Header */}
        <div className="flex items-center justify-between">
          <div>
            <div className="text-xs text-slate-500 font-medium uppercase tracking-wider">Analyze</div>
            <h1 className="text-xl font-semibold text-slate-900 mt-0.5">New Listing</h1>
          </div>
          <div className="flex items-center gap-2">
            {pendingCount > 0 && (
              <div className="flex items-center gap-1.5 text-xs text-blue-600 bg-blue-50 px-3 py-1.5 rounded-full">
                <Loader2 className="h-3 w-3 animate-spin" />
                {pendingCount} analysing…
              </div>
            )}
            {sheetsConfigured && (
              <button
                onClick={syncToSheets}
                disabled={syncing}
                title={selectedIds.size > 0 ? `Sync ${selectedIds.size} selected to Google Sheets` : "Sync all published to Google Sheets"}
                className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-slate-200 bg-white text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {syncing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sheet className="h-3.5 w-3.5 text-green-600" />}
                Sheets
              </button>
            )}
            <button
              onClick={onExport}
              disabled={!canExport}
              className="px-4 py-2 rounded-xl bg-slate-900 text-white text-sm font-medium shadow-sm disabled:opacity-50 hover:bg-slate-700 transition-colors"
            >
              Export CSV
            </button>
          </div>
        </div>

        {/* Error banner */}
        {error && (
          <div className="flex items-center gap-3 bg-red-50 border border-red-200 text-red-700 text-sm px-4 py-3 rounded-xl">
            <AlertTriangle className="h-4 w-4 flex-shrink-0" />
            <span className="flex-1">{error}</span>
            <button onClick={() => setError(null)} className="text-red-400 hover:text-red-600"><X className="h-4 w-4" /></button>
          </div>
        )}

        {/* eBay status bar */}
        <div className="bg-white border border-slate-200 rounded-2xl px-4 py-3 flex items-center justify-between gap-4 flex-wrap shadow-sm">
          <div className="flex items-center gap-3 flex-wrap">
            <div className={`flex items-center gap-1.5 text-xs font-medium px-2.5 py-1 rounded-full ${ebayStatus?.connected ? "bg-emerald-50 text-emerald-700" : "bg-amber-50 text-amber-700"}`}>
              <div className={`h-1.5 w-1.5 rounded-full ${ebayStatus?.connected ? "bg-emerald-500" : "bg-amber-500"}`} />
              {ebayStatus?.connected ? "eBay Connected" : "eBay Not Connected"}
            </div>
            {ebayStatus?.store && (
              <span className="text-xs text-slate-500">Store: <span className="text-slate-700 font-medium">{ebayStatus.store}</span></span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <button onClick={connectEbay} disabled={ebayBusy} className="text-xs px-3 py-1.5 rounded-lg bg-slate-900 text-white hover:bg-slate-700 disabled:opacity-50">Connect Store</button>
            <button onClick={refreshEbayStatus} disabled={ebayBusy} className="text-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50">
              <RefreshCw className="h-3 w-3 text-slate-600" />
            </button>
            <button onClick={completeManual} disabled={ebayBusy} className="text-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50">Manual Connect</button>
          </div>
        </div>

        {/* Scope upgrade warning — shown when stored token is missing required scopes */}
        {ebayStatus?.needsScopeUpgrade && (
          <div className="flex items-start gap-3 bg-amber-50 border border-amber-200 text-amber-800 text-sm px-4 py-3 rounded-2xl shadow-sm">
            <AlertTriangle className="h-4 w-4 flex-shrink-0 mt-0.5 text-amber-600" />
            <div className="flex-1">
              <span className="font-semibold">Token refresh required</span> — please reconnect your store to enable Orders, Campaigns and Analytics.
            </div>
            <button
              onClick={connectEbay}
              disabled={ebayBusy}
              className="flex-shrink-0 text-xs px-3 py-1.5 rounded-lg bg-amber-700 text-white hover:bg-amber-800 disabled:opacity-50 font-medium"
            >
              Reconnect
            </button>
          </div>
        )}

        {/* URL input */}
        <div className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm">
          <div className="text-sm font-semibold text-slate-900">Analyze Supplier URLs</div>
          <div className="text-xs text-slate-500 mt-0.5">One URL per line. Supports Amazon, Walmart, Etsy, Shopify, Alibaba, SilverPalace and most other sites.</div>
          <textarea
            className="mt-3 w-full min-h-[96px] border border-slate-200 rounded-xl px-3 py-2.5 text-sm text-slate-900 bg-white focus:outline-none focus:ring-2 focus:ring-slate-900/20 placeholder:text-slate-400 resize-none"
            placeholder={"https://www.amazon.com/...\nhttps://silverpalaceinc.com/..."}
            value={urlsText}
            onChange={(e) => setUrlsText(e.target.value)}
          />
          {urlValidations.length > 0 && (
            <div className="mt-2 space-y-1">
              {urlValidations.map((v, i) => (
                v.status === "ok" ? null : (
                  <div
                    key={i}
                    className={`text-xs ${v.status === "error" ? "text-red-600" : "text-amber-600"}`}
                  >
                    <span className="font-mono opacity-70 truncate inline-block max-w-[40%] align-middle">{v.line}</span>
                    <span className="mx-1">—</span>
                    <span>{v.message}</span>
                  </div>
                )
              ))}
            </div>
          )}
          <div className="mt-3 flex items-center gap-3">
            <button
              className="px-5 py-2 rounded-xl bg-slate-900 text-white text-sm font-medium shadow-sm hover:bg-slate-700 transition-colors disabled:opacity-50 flex items-center gap-2"
              onClick={onAnalyze}
              disabled={loading || !urlsText.trim() || hasInvalidUrl}
            >
              {loading && <Loader2 className="h-4 w-4 animate-spin" />}
              {loading ? "Analyzing…" : "Analyze"}
            </button>
            <button
              className="px-3 py-2 rounded-xl border border-slate-200 bg-white text-sm text-slate-600 hover:bg-slate-50"
              onClick={() => { refreshProducts(); startPolling(); }}
              title="Refresh products"
            >
              <RefreshCw className="h-3.5 w-3.5 text-slate-600" />
            </button>
          </div>
        </div>

        {/* Products table */}
        <div className="bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between">
            <div className="text-sm font-semibold text-slate-900">
              Products
              {products.length > 0 && <span className="ml-2 text-xs text-slate-500 font-normal">{products.length} total</span>}
            </div>
            <div className="flex items-center gap-2">
              {selectedIds.size > 0 && (
                <button onClick={deleteSelected} className="text-xs px-3 py-1.5 rounded-lg border border-red-200 text-red-600 bg-white hover:bg-red-50">
                  Delete {selectedIds.size}
                </button>
              )}
              {products.length > 0 && (
                <button
                  onClick={async () => {
                    await fetch("/api/products/recheck-stock", { method: "POST" });
                    setTimeout(() => refreshProducts(), 4000);
                  }}
                  className="text-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 flex items-center gap-1"
                  title="Re-check supplier stock status for all products"
                >
                  <RefreshCw className="h-3 w-3" /> Stock
                </button>
              )}
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="bg-slate-50 text-xs text-slate-500 font-medium">
                  <th className="p-3 w-10 text-left">
                    <input
                      type="checkbox"
                      checked={products.length > 0 && selectedIds.size === products.length}
                      onChange={() => setSelectedIds((prev) => prev.size === products.length ? new Set() : new Set(products.map((p) => p.id)))}
                      className="rounded"
                    />
                  </th>
                  <th className="p-3 text-left w-20">Image</th>
                  <th className="p-3 text-left">Product</th>
                  <th className="p-3 text-right w-28">List Price</th>
                  <th className="p-3 text-right w-24">Cost</th>
                  <th className="p-3 text-right w-24">Profit</th>
                  <th className="p-3 text-center w-24">Demand</th>
                  <th className="p-3 text-center w-24">SEO</th>
                  <th className="p-3 text-right w-32">Actions</th>
                </tr>
              </thead>
              <tbody>
                {products.map((p) => (
                  <ProductRow
                    key={p.id}
                    p={p}
                    selected={selectedIds.has(p.id)}
                    onToggle={() => setSelectedIds((prev) => { const n = new Set(prev); n.has(p.id) ? n.delete(p.id) : n.add(p.id); return n; })}
                    onDelete={() => deleteProduct(p.id)}
                    onPublish={(mode, varIdx) => publishProduct(p, mode, varIdx)}
                    onUpdateCover={(url) => updateCover(p, url)}
                    onRemoveBg={() => removeBg(p)}
                    onFieldChange={(field, value) => updateProductField(p.id, field, value)}
                    publishing={publishingIds.has(p.id) || removingBgIds.has(p.id)}
                  />
                ))}
                {products.length === 0 && (
                  <tr>
                    <td colSpan={9} className="py-16 text-center">
                      <div className="flex flex-col items-center gap-3 text-slate-500">
                        <Package className="h-8 w-8 text-slate-300" />
                        <div className="text-sm">No products yet. Paste supplier URLs above and click Analyze.</div>
                      </div>
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </Layout>
  );
}
