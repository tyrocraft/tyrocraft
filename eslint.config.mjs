// Static check of the Studio's scripts (docs/DEVELOPMENT.md). They need no build step: this is
// for development only. The scripts share their functions as globals, in the order of index.html.
import { readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(`${import.meta.dirname}/.eslint/`);
const js = require("@eslint/js");
const globals = require("globals");

const dir = `${import.meta.dirname}/agent_framework/studio/static/`;
const scripts = readdirSync(dir).filter((file) => file.endsWith(".js"));
// What each script defines at its top level, for the others
const defined = Object.fromEntries(scripts.map((file) => [file,
  [...readFileSync(dir + file, "utf8").matchAll(/^(?:async )?(function\*?|const|let|class) (\w+)|\b(?:root|window)\.(\w+) = /gm)]
    .map((match) => [match[2] ?? match[3], match[1] === "let" ? "writable" : "readonly"])]));

export default scripts.map((file) => ({
  files: [`agent_framework/studio/static/${file}`],
  ...js.configs.recommended,
  languageOptions: {
    ecmaVersion: 2024,
    sourceType: "script",
    globals: {
      ...globals.browser,
      module: "readonly",
      ...Object.fromEntries(scripts.filter((other) => other !== file).flatMap((other) => defined[other])),
    },
  },
  rules: {
    ...js.configs.recommended.rules,
    // Functions that only other scripts use are fine; variables inside functions are not
    "no-unused-vars": ["error", { vars: "local", args: "after-used", caughtErrors: "none", ignoreRestSiblings: true }],
    "no-empty": ["error", { allowEmptyCatch: true }],
  },
}));
