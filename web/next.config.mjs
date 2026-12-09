import { fileURLToPath } from "node:url";

export default {
  output: "export",
  devIndicators: false,
  turbopack: { root: fileURLToPath(new URL("..", import.meta.url)) },
};
