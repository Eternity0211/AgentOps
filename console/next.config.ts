import type { NextConfig } from "next";

import { resolveInternalApiUrl } from "./src/lib/server-config";

const internalApiUrl = resolveInternalApiUrl(
  process.env.AGENTOPS_INTERNAL_API_URL,
);

const nextConfig: NextConfig = {
  experimental: {
    agentUpgrade: "security",
  },
  poweredByHeader: false,
  reactStrictMode: true,
  output: "standalone",
  async rewrites() {
    return [
      {
        source: "/api/v1/:path*",
        destination: `${internalApiUrl}/api/v1/:path*`,
      },
      {
        source: "/auth/:path*",
        destination: `${internalApiUrl}/auth/:path*`,
      },
    ];
  },
};

export default nextConfig;
