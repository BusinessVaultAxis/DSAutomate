import { Link } from "wouter";
import { cn } from "@/lib/utils";
import { Package2, BarChart3, Settings, Github } from "lucide-react";

export function Layout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-background flex flex-col md:flex-row">
      {/* Sidebar Navigation */}
      <aside className="w-full md:w-64 border-r border-border/40 bg-card/30 backdrop-blur-sm sticky top-0 md:h-screen z-10">
        <div className="p-6">
          <Link href="/" className="flex items-center gap-2 font-display text-xl font-bold text-foreground hover:text-primary transition-colors">
            <div className="h-8 w-8 rounded-lg bg-primary/20 flex items-center justify-center text-primary">
              <Package2 className="h-5 w-5" />
            </div>
            eBay Lister
          </Link>
        </div>
        
        <nav className="px-4 space-y-1">
          <Link href="/" className={cn(
            "flex items-center gap-3 px-4 py-3 rounded-lg text-sm font-medium transition-all duration-200",
            "bg-primary/10 text-primary" // Active state style (simplified for now)
          )}>
            <BarChart3 className="h-4 w-4" />
            Dashboard
          </Link>
          <div className="pt-4 mt-4 border-t border-border/40 px-4 text-xs font-semibold text-muted-foreground uppercase tracking-wider">
            System
          </div>
          <button className="w-full flex items-center gap-3 px-4 py-3 rounded-lg text-sm font-medium text-muted-foreground hover:bg-muted/50 hover:text-foreground transition-all duration-200">
            <Settings className="h-4 w-4" />
            Settings
          </button>
        </nav>

        <div className="absolute bottom-6 left-0 w-full px-6">
          <a 
            href="https://github.com" 
            target="_blank" 
            rel="noopener noreferrer"
            className="flex items-center gap-2 text-xs text-muted-foreground hover:text-foreground transition-colors"
          >
            <Github className="h-3 w-3" />
            View Source
          </a>
        </div>
      </aside>

      {/* Main Content */}
      <main className="flex-1 p-4 md:p-8 overflow-auto">
        <div className="max-w-7xl mx-auto animate-fade-in">
          {children}
        </div>
      </main>
    </div>
  );
}
