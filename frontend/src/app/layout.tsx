import type { ReactNode } from "react";
import type { Metadata } from "next";
import { Inter } from "next/font/google";

import "./globals.css";

import { Navigation } from "@/components/layout/navigation";
import { DEBUG_UI_ENABLED, DebugProvider } from "@/lib/debugContext";
import { AxiosDebugInterceptor } from "@/components/debug/AxiosDebugInterceptor";
import { DebugDrawer } from "@/components/debug/DebugDrawer";

const inter = Inter({
  subsets: ["latin"],
  display: "swap",
});

export const metadata: Metadata = {
  title: "AutoApply",
  description: "Pipeline dashboard for AutoApply agents and application tracking.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: ReactNode;
}>) {
  return (
    <html lang="en">
      <body className={inter.className}>
        <DebugProvider>
          {/* Pipes every API call into the debug drawer (dev, or NEXT_PUBLIC_DEBUG=true) */}
          {DEBUG_UI_ENABLED && <AxiosDebugInterceptor />}

          {/* App frame: header + tabs stay fixed; only <main> scrolls. */}
          <div className="mx-auto flex h-[100dvh] w-full max-w-7xl flex-col gap-3 overflow-hidden px-3 py-3 sm:gap-4 sm:px-6 sm:py-4 lg:px-8">
            <header className="flex shrink-0 flex-col gap-3">
              <div className="panel overflow-hidden">
                <div className="flex flex-col gap-1 px-5 py-3 md:flex-row md:items-center md:justify-between md:gap-6">
                  <div className="min-w-0">
                    <p className="text-[11px] font-semibold uppercase tracking-[0.28em] text-sky-700 dark:text-sky-300">
                      AutoApply Control Room
                    </p>
                    <h1 className="truncate text-lg font-semibold tracking-tight text-slate-950 sm:text-xl dark:text-white">
                      Track the pipeline, review edge cases, and watch agents move.
                    </h1>
                  </div>
                  <div className="hidden max-w-xs text-xs text-slate-600 lg:block dark:text-slate-300">
                    A lightweight Next.js shell for the FastAPI, RabbitMQ, Redis, and
                    Gmail-driven automation flow.
                  </div>
                </div>
              </div>
              <Navigation />
            </header>
            <main className="min-h-0 flex-1 overflow-y-auto overscroll-contain rounded-3xl">{children}</main>
          </div>

          {/* Floating debug drawer — hidden in production unless NEXT_PUBLIC_DEBUG=true */}
          {DEBUG_UI_ENABLED && <DebugDrawer />}
        </DebugProvider>
      </body>
    </html>
  );
}
