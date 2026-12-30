/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        lavender: "#E9E2F0",
        lilac: "#F6F2F8",
        ivory: "#FFFFFF",
        // DEFAULT is for borders, tints and decoration only: it is too light
        // to carry text. Text, links and filled buttons use 600/700 (>= 4.5:1).
        violet: { DEFAULT: "#B99ACB", 50: "#F5EFF9", 500: "#9A74B2", 600: "#7B5494", 700: "#64427A" },
        coral: { DEFAULT: "#D9957E", 600: "#A8502F" },
        plum: "#51445E",
        muted: "#6E627A", // secondary text, >= 4.5:1 on every surface
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "sans-serif"],
      },
      boxShadow: {
        card: "0 1px 2px rgb(81 68 94 / 0.05), 0 4px 16px -8px rgb(81 68 94 / 0.10)",
      },
    },
  },
  plugins: [],
};
