import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import openapiTS, { astToString } from "openapi-typescript";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const OPENAPI_PATH = path.join(REPO_ROOT, "contracts", "openapi.json");
const GENERATED_OUTPUT_PATH = path.join(REPO_ROOT, "contracts", "generated", "openapi.d.ts");

const FILE_HEADER = [
  "// GENERATED FILE — DO NOT EDIT MANUALLY.",
  "// Source: contracts/openapi.json",
  "// Regenerate via: pnpm --dir apps/mobile run generate:api",
  "",
].join("\n");

function normalizeLineEndings(text) {
  return text.replace(/\r\n/g, "\n").trimEnd() + "\n";
}

async function renderOpenApiTypes() {
  const schemaUrl = pathToFileURL(OPENAPI_PATH);
  const ast = await openapiTS(schemaUrl, {
    alphabetize: true,
    exportType: true,
  });
  return normalizeLineEndings(FILE_HEADER + astToString(ast));
}

async function main() {
  const isCheck = process.argv.includes("--check");
  const expected = await renderOpenApiTypes();

  if (isCheck) {
    let actual;
    try {
      actual = normalizeLineEndings(await fs.readFile(GENERATED_OUTPUT_PATH, "utf-8"));
    } catch {
      console.error(
        `Missing generated TypeScript OpenAPI types at ${GENERATED_OUTPUT_PATH}. Run: pnpm --dir apps/mobile run generate:api`
      );
      process.exit(1);
    }
    if (actual !== expected) {
      console.error(
        `Generated TypeScript OpenAPI types are out of date: ${GENERATED_OUTPUT_PATH}\n` +
          "Run: pnpm --dir apps/mobile run generate:api"
      );
      process.exit(1);
    }
    console.log(`Generated TypeScript OpenAPI types are up to date: ${GENERATED_OUTPUT_PATH}`);
    return;
  }

  await fs.mkdir(path.dirname(GENERATED_OUTPUT_PATH), { recursive: true });
  await fs.writeFile(GENERATED_OUTPUT_PATH, expected, "utf-8");
  console.log(`Wrote generated TypeScript OpenAPI types: ${GENERATED_OUTPUT_PATH}`);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
