import type { Metadata } from "next";
// @ts-expect-error Next.js handles CSS side-effect imports at runtime.
import "./globals.css";

export const metadata: Metadata = {
  title: "Livat Hammersmith Search",
  description: "Find shops, food, services and more at Livat Hammersmith.",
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
