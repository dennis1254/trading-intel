import type { Metadata } from "next";
import { Suspense } from "react";
import "./globals.css";
import { Nav } from "@/components/Nav";

export const metadata: Metadata = {
  title: "Trading Intelligence",
  description: "Market analysis and trade-setup scanner. Analysis only; not financial advice.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-zinc-950 font-sans text-zinc-100 antialiased">
        <Suspense fallback={<div className="h-14 border-b border-zinc-800" />}><Nav /></Suspense>
        <main className="mx-auto max-w-7xl px-4 py-6">{children}</main>
        <footer className="mx-auto max-w-7xl px-4 pb-8 text-xs text-zinc-500">
          Analysis tool only. Scores rank setup quality; they are not probabilities of profit. No trades are executed.
        </footer>
      </body>
    </html>
  );
}
