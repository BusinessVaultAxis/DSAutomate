import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

interface StatusBadgeProps {
  status?: string | null;
  type?: "demand" | "status";
  className?: string;
}

export function StatusBadge({ status, type = "status", className }: StatusBadgeProps) {
  if (!status) return <Badge variant="outline" className={cn("text-muted-foreground", className)}>Unknown</Badge>;

  if (type === "demand") {
    const normalized = status.toLowerCase();
    const colorClass = 
      normalized === "high" ? "bg-emerald-500/15 text-emerald-500 hover:bg-emerald-500/25 border-emerald-500/20" :
      normalized === "medium" ? "bg-amber-500/15 text-amber-500 hover:bg-amber-500/25 border-amber-500/20" :
      "bg-rose-500/15 text-rose-500 hover:bg-rose-500/25 border-rose-500/20";

    return (
      <Badge variant="outline" className={cn("font-medium border", colorClass, className)}>
        {status} Demand
      </Badge>
    );
  }

  // Workflow Status
  const normalized = status.toLowerCase();
  const colorClass = 
    normalized === "analyzed" ? "bg-blue-500/15 text-blue-400 border-blue-500/20" :
    normalized === "ready" ? "bg-emerald-500/15 text-emerald-400 border-emerald-500/20" :
    normalized === "exported" ? "bg-purple-500/15 text-purple-400 border-purple-500/20" :
    "bg-gray-500/15 text-gray-400 border-gray-500/20";

  return (
    <Badge variant="outline" className={cn("capitalize font-medium border", colorClass, className)}>
      {status}
    </Badge>
  );
}
