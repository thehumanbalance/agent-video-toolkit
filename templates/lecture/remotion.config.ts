import { Config } from "@remotion/cli/config";
import fs from "fs";
import path from "path";

Config.setVideoImageFormat("jpeg");
Config.setOverwriteOutput(true);

// Ensure shared lib/ imports resolve packages from this project's node_modules
// Without this, imports like `@remotion/transitions` in lib/transitions/ fail
// because webpack resolves them relative to lib/, not the project root.
Config.overrideWebpackConfig((config) => {
  return {
    ...config,
    resolve: {
      ...config.resolve,
      modules: [
        path.resolve(process.cwd(), "node_modules"),
        ...(config.resolve?.modules || ["node_modules"]),
      ],
    },
  };
});

// Cloud sessions (Claude Code on the web): Chrome has to go through the session's HTTPS proxy, or
// Google Fonts and any other remote asset hang the render. The setup script points REMOTION_CHROME
// at scripts/cloud-chrome.sh; unset, Remotion uses its own browser as usual. See docs/cloud.md.
if (process.env.REMOTION_CHROME && fs.existsSync(process.env.REMOTION_CHROME)) {
  Config.setBrowserExecutable(process.env.REMOTION_CHROME);
}
