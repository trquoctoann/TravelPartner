"use strict";
const { withSettingsGradle } = require("expo/config-plugins");
const { verifyLockedSdk } = require("../scripts/verify-locked-sdk.cjs");

const BEGIN = "// TravelPartner locked SDK source build BEGIN";
const BLOCK = `${BEGIN}
includeBuild(new File(rootDir, '../node_modules/react-native')) {
  dependencySubstitution {
    substitute(module('com.facebook.react:react-android')).using(project(':packages:react-native:ReactAndroid'))
    substitute(module('com.facebook.react:react-native')).using(project(':packages:react-native:ReactAndroid'))
  }
}
// Hermes remains the exact official0.76.9 artifact; the builder's owned init script
// substitutes the React source project's compileOnly project dependency as well.
// TravelPartner locked SDK source build END`;

function injectSourceBuild(contents) {
  if (contents.includes(BEGIN)) {
    if (!contents.includes(BLOCK)) throw new Error("Locked SDK source-build settings drift");
    return contents;
  }
  return contents.trimEnd() + "\n\n" + BLOCK + "\n";
}
function withLockedSdkSourceBuild(config) {
  verifyLockedSdk();
  return withSettingsGradle(config, mod => {
    mod.modResults.contents = injectSourceBuild(mod.modResults.contents);
    return mod;
  });
}
module.exports = withLockedSdkSourceBuild;
module.exports.injectSourceBuild = injectSourceBuild;
