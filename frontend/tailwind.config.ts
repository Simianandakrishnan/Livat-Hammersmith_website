import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        livat: {
          ink: "#1e1b3a",
          purple: "#302b68",
          "purple-rich": "#4a3f9f",
          violet: "#7169ad",
          yellow: "#ffd700",
          "yellow-glow": "#ffe94a",
          cream: "#faf8f2",
          coral: "#ff6b6b",
          teal: "#38d9a9",
          lavender: "#e8e4f8",
        },
      },
      fontFamily: {
        sans: ["DM Sans", "Arial", "sans-serif"],
        display: ["Manrope", "DM Sans", "Arial", "sans-serif"],
      },
      boxShadow: {
        soft: "0 18px 50px rgba(37, 34, 70, 0.10)",
        card: "0 12px 32px rgba(37, 34, 70, 0.12)",
      },
    },
  },
  plugins: [],
};

export default config;
