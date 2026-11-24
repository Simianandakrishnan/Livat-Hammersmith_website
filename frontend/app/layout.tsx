import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Livat Hammersmith | Shops, Food & Things to Do",
  description:
    "Discover shops, restaurants, services, offers and events at Livat Hammersmith.",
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
