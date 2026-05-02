import { Link, useLocation } from "wouter";
import { BarChart3, LayoutDashboard, Settings as SettingsIcon, Zap } from "lucide-react";

export function Layout({ children }: { children: React.ReactNode }) {
  const [location] = useLocation();

  const navItem = (href: string, label: string, Icon: React.ElementType) => {
    const active = location === href;
    return (
      <Link href={href}>
        <a
          className={`flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
            active
              ? "bg-slate-900 text-white"
              : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
          }`}
        >
          <Icon className="h-4 w-4 flex-shrink-0" />
          {label}
        </a>
      </Link>
    );
  };

  return (
    <div className="min-h-screen bg-slate-50 flex">
      {/* Sidebar */}
      <aside className="w-52 flex-shrink-0 border-r border-slate-200 bg-white flex flex-col">
        <div className="px-4 py-5 border-b border-slate-200">
          <div className="flex items-center gap-2">
            <div className="h-7 w-7 rounded-md bg-slate-900 flex items-center justify-center">
              <Zap className="h-4 w-4 text-white" />
            </div>
            <span className="font-semibold text-slate-900 text-sm tracking-tight">DSAutomate</span>
          </div>
        </div>

        <nav className="flex-1 px-3 py-4 space-y-1">
          {navItem("/", "Analyze", LayoutDashboard)}
          {navItem("/hub", "Hub", BarChart3)}
          {navItem("/settings", "Settings", SettingsIcon)}
        </nav>

        <div className="px-4 py-4 border-t border-slate-200">
          <div className="text-[10px] text-slate-400 font-medium uppercase tracking-wider">eBay Listing Automator</div>
        </div>
      </aside>

      {/* Main */}
      <main className="flex-1 min-w-0 overflow-auto">
        {children}
      </main>
    </div>
  );
}
