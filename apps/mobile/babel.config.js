const { assertSafePublicAuthEnv } = require("./scripts/validate-public-auth-env.cjs");

module.exports = function (api) {
  api.cache.never();
  assertSafePublicAuthEnv(process.env);
  return {
    presets: ["babel-preset-expo"],
  };
};
