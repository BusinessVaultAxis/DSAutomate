import { pgTable, text, serial, integer, jsonb, boolean, timestamp } from "drizzle-orm/pg-core";
import { createInsertSchema } from "drizzle-zod";
import { z } from "zod";

export const products = pgTable("products", {
  id: serial("id").primaryKey(),
  originalUrl: text("original_url").notNull(),
  title: text("title").notNull(),
  supplierPrice: text("supplier_price"),
  listingPrice: text("listing_price"),
  description: text("description"),
  bulletPoints: text("bullet_points"), // JSON array stored as text or just text
  images: text("images").array(),
  quantity: integer("quantity").default(10),
  demandScore: text("demand_score"), // Low, Medium, High
  demandDetails: jsonb("demand_details").$type<{
    sold7d?: number;
    sold30d?: number;
    avgPrice?: string;
    lastSoldDate?: string;
  }>(),
  status: text("status").default("analyzed"), // analyzed, ready, exported
  createdAt: timestamp("created_at").defaultNow(),
});

export const insertProductSchema = createInsertSchema(products).omit({ 
  id: true, 
  createdAt: true 
});

export type Product = typeof products.$inferSelect;
export type InsertProduct = z.infer<typeof insertProductSchema>;

export type AnalyzeRequest = { urls: string[] };
export type ExportRequest = { ids: number[] };
