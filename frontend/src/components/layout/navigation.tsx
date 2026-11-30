"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  AlertTriangle,
  Inbox,
  LayoutDashboard,
  Search,
  Settings2,
  Workflow,
} from "lucide-react";

import { cn } from "@/lib/utils";

const tabs = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { href: "/search", label: "Search", icon: Search },
  { href: "/runs", label: "Runs", icon: Workflow },
  { href: "/flagged", label: "Flagged Reviews", icon: AlertTriangle },
  { href: "/gmail", label: "Gmail Inbox", icon: Inbox },
  { href: "/logs", label: "Agent Logs", icon: Activity },
  { href: "/settings", label: "Settings", icon: Settings2 },
];

export function Navigation() {
  const pathname = usePathname();

  return (
    <nav className="rounded-3xl border border-white/50 bg-white/75 p-2 shadow-panel backdrop-blur dark:border-white/10 dark:bg-slate-900/70">
      {/* One row of tabs at their natural width; swipe sideways if the screen is too narrow. */}
      <div className="flex gap-1.5 overflow-x-auto xl:justify-between">
        {tabs.map((tab) => {
          const Icon = tab.icon;
          const active = pathname === tab.href;

          return (
            <Link
              key={tab.href}
              href={tab.href}
              className={cn(
                "group flex shrink-0 items-center gap-2 whitespace-nowrap rounded-2xl px-2.5 py-2 text-sm font-medium transition",
                active
                  ? "bg-slate-950 text-white dark:bg-sky-500 dark:text-slate-950"
                  : "text-slate-700 hover:bg-slate-950/5 dark:text-slate-200 dark:hover:bg-white/5",
              )}
            >
              <span
                className={cn(
                  "rounded-xl p-1.5 transition",
                  active
                    ? "bg-white/10 dark:bg-slate-950/20"
                    : "bg-slate-950/5 group-hover:bg-slate-950/10 dark:bg-white/5 dark:group-hover:bg-white/10",
                )}
              >
                <Icon className="h-4 w-4" />
              </span>
              <span>{tab.label}</span>
            </Link>
          );
        })}
      </div>
    </nav>
  );
}
