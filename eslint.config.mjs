import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  //override next default ignores
  globalIgnores([
    //next default ignores
    ".next/**",
    ".venv/**",
    ".local-build/**",
    ".browser-build/**",
    "public/browser/**",
    "out/**",
    "build/**",
    "output/**",
    "runtime/**",
    "next-env.d.ts",
  ]),
]);

export default eslintConfig;
