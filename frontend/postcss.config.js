module.exports = {
  plugins: {
    "@tailwindcss/postcss": {},
    // After Tailwind: fd opacity utilities must not keep the solid-token fallback.
    "./src/styles/foundryOpacity.js": {},
    autoprefixer: {},
  },
}
