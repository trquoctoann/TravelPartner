const path = require("node:path");
const base = require("../../../apps/mobile/jest.config.js");

module.exports = {
  ...base,
  displayName: "DUX-02 host feasibility",
  rootDir: path.resolve(__dirname, "../../../apps/mobile"),
  roots: [__dirname],
  modulePaths: [path.resolve(__dirname, "../../../apps/mobile/node_modules")],
  testMatch: ["<rootDir>/../../engineering/ux/proofs/**/*.test.tsx"],
  cacheDirectory: path.resolve(__dirname, "../../../.local/dux02-jest-cache"),
};
