/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        lavender: "#E9E2F0",
        lilac: "#F6F2F8",
        ivory: "#FFFCF7",
        violet: "#B99ACB",
        coral: "#D9957E",
        plum: "#51445E",
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
};
