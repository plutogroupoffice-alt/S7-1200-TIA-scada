/** @type {import('tailwindcss').Config} */
export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Cairo"', '"Segoe UI"', "Tahoma", "sans-serif"],
        mono: ['"JetBrains Mono"', "Consolas", "monospace"],
      },
      colors: {
        pluto: {
          navy: "#032E47",
          navyDark: "#011A29",
          navyLight: "#09486B",
          amber: "#FFB703",
          amberDark: "#DF9E00",
        },
      },
    },
  },
  plugins: [],
};
