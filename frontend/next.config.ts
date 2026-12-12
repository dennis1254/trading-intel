import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  /* config options here */
  // The dev server only trusts "localhost" by default; without this, opening the dashboard at
  // 127.0.0.1:3000 loads the page but blocks its scripts, so no button works.
  allowedDevOrigins: ["127.0.0.1"],
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
