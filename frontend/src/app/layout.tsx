import type { Metadata } from "next";
import { Suspense } from "react";
import "./globals.css";
import { ConfirmHost } from "@/components/ConfirmDialog";
import { Shell } from "@/components/Shell";

export const metadata: Metadata = {
  title: "Trading Intelligence",
  description: "Market analysis and trade-setup scanner. Analysis only; not financial advice.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-zinc-950 font-sans text-zinc-100 antialiased">
        <Suspense fallback={<div className="min-h-screen" />}>
          <Shell>{children}</Shell>
        </Suspense>
        <ConfirmHost />
      </body>
    </html>
  );
}
