import coreWebVitals from "eslint-config-next/core-web-vitals";

const config = [
  ...coreWebVitals,
  {
    rules: {
      // Pages load their data in an effect when they open, which sets a "loading" state first.
      "react-hooks/set-state-in-effect": "off",
    },
  },
  { ignores: [".next/**", "next-env.d.ts"] },
];

export default config;
