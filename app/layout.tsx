import type { Metadata } from "next";
import type { ReactNode } from "react";
import { Archivo, Martian_Mono } from "next/font/google";
import "./globals.css";

/** Runs before paint so a saved ELI10 choice (or ?eli=1) doesn't flash. Toggle lives in app/eli.tsx. */
const ELI_BOOT = `try{var q=new URLSearchParams(location.search).get("eli");if(q==="1"||q==="0")localStorage.setItem("eli",q);if(localStorage.getItem("eli")==="1")document.documentElement.dataset.eli="1"}catch(e){}`;

const archivo = Archivo({
  subsets: ["latin"],
  axes: ["wdth"],
  variable: "--font-archivo",
});

const martian = Martian_Mono({
  subsets: ["latin"],
  axes: ["wdth"],
  variable: "--font-martian",
});

export const metadata: Metadata = {
  title: "Atlas — the numbers",
  description:
    "Measured results for Atlas on gpt-6.1-sol: every task on the dev3 benchmark, the reuse ladder, replay latency, batching and mapping cost.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className={`${archivo.variable} ${martian.variable}`} suppressHydrationWarning>
      <body>
        <script type="text/javascript" suppressHydrationWarning dangerouslySetInnerHTML={{ __html: ELI_BOOT }} />
        {children}
      </body>
    </html>
  );
}
