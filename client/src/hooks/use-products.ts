import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, buildUrl } from "@shared/routes";
import type { InsertProduct, Product } from "@shared/schema";
import { useToast } from "@/hooks/use-toast";

async function safeJson(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

/* =========================
   GET /api/products
========================= */
export function useProducts() {
  return useQuery({
    queryKey: [api.products.list.path],
    queryFn: async () => {
      const res = await fetch(api.products.list.path);
      if (!res.ok) throw new Error("Failed to fetch products");

      const payload = await safeJson(res);
      return api.products.list.responses[200].parse(payload);
    },
  });
}

/* =========================
   GET /api/products/:id
========================= */
export function useProduct(id: number) {
  return useQuery({
    queryKey: [api.products.get.path, id],
    queryFn: async () => {
      const url = buildUrl(api.products.get.path, { id });
      const res = await fetch(url);
      if (!res.ok) throw new Error("Product not found");

      const payload = await safeJson(res);
      return api.products.get.responses[200].parse(payload);
    },
    enabled: !isNaN(id),
  });
}

/* =========================
   POST /api/analyze  ✅ FIXED
========================= */
export function useAnalyzeProducts() {
  const queryClient = useQueryClient();
  const { toast } = useToast();

  return useMutation({
    mutationFn: async (urls: string[]) => {
      const res = await fetch(api.products.analyze.path, {
        method: api.products.analyze.method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ urls }),
      });

      const payload = await safeJson(res);

      if (!res.ok) {
        throw new Error(
          typeof payload === "string" ? payload : "Failed to analyze products"
        );
      }

      // 🔑 Backend returns SINGLE product → normalize to array
      const products: Product[] = Array.isArray(payload)
        ? api.products.analyze.responses[200].parse(payload)
        : [api.products.get.responses[200].parse(payload)];

      return products;
    },

    onSuccess: (products) => {
      // Update product list immediately
      queryClient.setQueryData<Product[]>([api.products.list.path], (existing) => {
        const prev = Array.isArray(existing) ? existing : [];
        const byId = new Map<number, Product>();
        for (const p of prev) byId.set(p.id, p);
        for (const p of products) byId.set(p.id, p);
        return Array.from(byId.values()).sort((a, b) => a.id - b.id);
      });

      // Update individual caches
      for (const p of products) {
        queryClient.setQueryData([api.products.get.path, p.id], p);
      }

      toast({
        title: "Analysis Complete",
        description: `Analyzed ${products.length} product${
          products.length === 1 ? "" : "s"
        }.`,
      });
    },

    onError: (error) => {
      toast({
        title: "Analysis Failed",
        description: error instanceof Error ? error.message : String(error),
        variant: "destructive",
      });
    },
  });
}

/* =========================
   PUT /api/products/:id
========================= */
export function useUpdateProduct() {
  const queryClient = useQueryClient();
  const { toast } = useToast();

  return useMutation({
    mutationFn: async ({ id, ...updates }: { id: number } & Partial<InsertProduct>) => {
      const url = buildUrl(api.products.update.path, { id });
      const res = await fetch(url, {
        method: api.products.update.method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updates),
      });

      if (!res.ok) throw new Error("Failed to update product");

      const payload = await safeJson(res);
      return api.products.update.responses[200].parse(payload);
    },
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: [api.products.list.path] });

      toast({
        title: "Product Updated",
        description: "Changes saved.",
      });
    },
  });
}

/* =========================
   DELETE /api/products/:id
========================= */
export function useDeleteProduct() {
  const queryClient = useQueryClient();
  const { toast } = useToast();

  return useMutation({
    mutationFn: async (id: number) => {
      const url = buildUrl(api.products.delete.path, { id });
      const res = await fetch(url, { method: api.products.delete.method });
      if (!res.ok) throw new Error("Failed to delete product");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: [api.products.list.path] });

      toast({
        title: "Product Deleted",
        description: "Product removed.",
      });
    },
  });
}

/* =========================
   POST /api/export  ✅ RESTORED
========================= */
export function useExportProducts() {
  const { toast } = useToast();

  return useMutation({
    mutationFn: async (ids: number[]) => {
      const res = await fetch(api.products.export.path, {
        method: api.products.export.method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids }),
      });

      if (!res.ok) throw new Error("Export failed");

      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "export.csv";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
    },
    onSuccess: () => {
      toast({
        title: "Export complete",
        description: "CSV downloaded.",
      });
    },
    onError: (error) => {
      toast({
        title: "Export failed",
        description: error instanceof Error ? error.message : String(error),
        variant: "destructive",
      });
    },
  });
}
