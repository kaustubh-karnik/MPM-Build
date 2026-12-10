import type { Metadata } from "next";
// Fonts are bundled from npm (@fontsource) so the build never downloads from Google.
import "@fontsource/syne/latin-400.css";
import "@fontsource/syne/latin-500.css";
import "@fontsource/syne/latin-600.css";
import "@fontsource/syne/latin-700.css";
import "@fontsource/dm-sans/latin-400.css";
import "@fontsource/dm-sans/latin-500.css";
import "@fontsource/dm-sans/latin-700.css";
import "@fontsource/jetbrains-mono/latin-400.css";
import "@fontsource/jetbrains-mono/latin-500.css";
import "@fontsource/jetbrains-mono/latin-600.css";
import "./globals.css";

const APP_TITLE = (process.env.NEXT_PUBLIC_APP_TITLE ?? "MPM Build").trim();
const APP_DESCRIPTION =
  (process.env.NEXT_PUBLIC_APP_DESCRIPTION ?? "Self-hosted coding agent").trim();

export const metadata: Metadata = {
  title: APP_TITLE,
  description: APP_DESCRIPTION,
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}